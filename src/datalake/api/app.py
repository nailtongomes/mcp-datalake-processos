"""API HTTP (FastAPI, rotas assíncronas)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import insert, select

from .. import __version__, conhecimento, consultas, estados
from ..biblioteca import BibliotecaInvalida
from ..chaves import normalizar_entidade
from ..config import Settings
from ..db import current_revision, head_revision
from ..ficha import ficha_markdown
from ..ingestao import Entrada, ingerir
from ..manutencao import descartar_corpos
from ..pipeline import Conflito, NaoEncontrado
from ..schema import auditoria
from ..servicos import Servicos
from .auth import Autenticador, Identidade, exigir

log = logging.getLogger(__name__)

_TEXTO_CURTO = r"^[A-Za-z0-9._@-]{1,80}$"
_UI = Path(__file__).with_name("ui.html")


class BrutoIn(BaseModel):
    chave: str = Field(max_length=300, description="fonte:entidade:tipo")
    conteudo: str | dict[str, Any] | list[Any] = Field(
        description="HTML, texto ou JSON (texto ou objeto) como foi capturado"
    )
    origem: str | None = Field(default=None, max_length=2000, description="URL ou sistema")
    motor: str | None = Field(default=None, pattern=_TEXTO_CURTO)
    formato: Literal["html", "json", "texto"] | None = None
    clientes: list[Annotated[str, Field(pattern=_TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    etiquetas: list[Annotated[str, Field(max_length=80)]] = Field(
        default_factory=list, max_length=20, description="etiquetas da entidade (D-21)"
    )
    metadados: dict[str, Any] | None = None
    capturado_em: datetime | None = None

    def entrada(self) -> Entrada:
        return Entrada(**self.model_dump())


class LoteIn(BaseModel):
    itens: list[BrutoIn] = Field(min_length=1)


class ClassificacaoIn(BaseModel):
    dados: dict[str, Any]
    autor: str | None = Field(default=None, pattern=_TEXTO_CURTO)


class DescarteIn(BaseModel):
    motivo: str = Field(min_length=3, max_length=300)


class EtiquetagemIn(BaseModel):
    etiquetas: list[Annotated[str, Field(max_length=80)]] = Field(min_length=1, max_length=20)
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(min_length=1, max_length=5000)
    remover: bool = False


class VisaoIn(BaseModel):
    cliente: str = Field(pattern=_TEXTO_CURTO)
    etiqueta: str = Field(max_length=80)
    ativa: bool = True


class ResolucaoIn(BaseModel):
    campo: str = Field(max_length=80)
    valor: Any
    motivo: str | None = Field(default=None, max_length=500)


async def _auditar(
    servicos: Servicos, quem: Identidade, acao: str, alvo: str | None, detalhes: Any = None
) -> None:
    async with servicos.db.escrita() as conn:
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(), quem=quem.impressao, acao=acao, alvo=alvo, detalhes=detalhes
            )
        )


async def _laco_manutencao(servicos: Servicos, parar: asyncio.Event) -> None:
    intervalo = servicos.settings.manutencao_intervalo_seconds
    while not parar.is_set():
        try:
            resultado = await descartar_corpos(servicos.db)
            log.info("retenção: %s", resultado)
        except Exception:
            log.exception("falha na manutenção")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), intervalo)


def create_app(
    settings: Settings, servicos: Servicos | None = None, tarefas: bool = True
) -> FastAPI:
    """``tarefas=False`` não sobe worker nem manutenção (testes chamam o pipeline direto)."""
    servicos = servicos or Servicos(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        info = await servicos.iniciar()
        log.info("biblioteca: %s", info)
        parar = asyncio.Event()
        rodando: list[asyncio.Task[None]] = []
        if tarefas and settings.worker_enabled:
            rodando.append(asyncio.create_task(servicos.pipeline.rodar(parar)))
            rodando.append(asyncio.create_task(_laco_manutencao(servicos, parar)))
        try:
            yield
        finally:
            parar.set()
            for t in rodando:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(t, 10)
            await servicos.fechar()

    app = FastAPI(
        title="datalake",
        version=__version__,
        description="Entra bruto, sai limpo e confiável; cada falha vira um script melhor.",
        lifespan=lifespan,
    )
    app.state.servicos = servicos
    app.state.autenticador = Autenticador(settings)

    @app.exception_handler(Conflito)
    async def _conflito(_: Request, exc: Conflito) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(NaoEncontrado)
    async def _nao_encontrado(_: Request, exc: NaoEncontrado) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(BibliotecaInvalida)
    async def _biblioteca(_: Request, exc: BibliotecaInvalida) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ValueError)
    async def _valor(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    robo = Depends(exigir("robo"))
    leitor = Depends(exigir("leitor", "ia"))
    ia = Depends(exigir("ia"))
    curador = Depends(exigir())

    # --- Saúde ----------------------------------------------------------------------------

    @app.get("/health", tags=["saúde"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", tags=["saúde"])
    async def ready() -> JSONResponse:
        atual = await asyncio.to_thread(current_revision, settings)
        alvo = await asyncio.to_thread(head_revision, settings)
        pronto = atual == alvo and bool(servicos.biblioteca.scripts or servicos.biblioteca.schemas)
        corpo = {"status": "ready" if pronto else "not_ready", "migracao": atual, "alvo": alvo}
        return JSONResponse(corpo, status_code=200 if pronto else 503)

    @app.get("/v1/quem-sou", tags=["saúde"])
    async def quem_sou(
        ident: Identidade = Depends(exigir("robo", "leitor", "ia")),
    ) -> dict[str, Any]:
        return {"papel": ident.papel, "cliente": ident.cliente, "token": ident.impressao}

    # --- Robôs ----------------------------------------------------------------------------

    @app.post("/v1/brutos", status_code=202, tags=["robôs"])
    async def enviar(item: BrutoIn, ident: Identidade = robo) -> dict[str, Any]:
        """Envia e esquece. ``status``: novo, repetido, nova_versao (ou invalido)."""
        [resultado] = await ingerir(servicos.db, [item.entrada()], ident.impressao)
        if resultado["status"] == "invalido":
            raise ValueError(resultado["erro"])
        servicos.pipeline.acordar.set()
        return resultado

    @app.post("/v1/brutos:lote", tags=["robôs"])
    async def enviar_lote(lote: LoteIn, ident: Identidade = robo) -> dict[str, Any]:
        if len(lote.itens) > settings.max_lote_itens:
            raise ValueError(f"no máximo {settings.max_lote_itens} itens por lote")
        resultados = await ingerir(servicos.db, [i.entrada() for i in lote.itens], ident.impressao)
        servicos.pipeline.acordar.set()
        contagem: dict[str, int] = {}
        for r in resultados:
            contagem[r["status"]] = contagem.get(r["status"], 0) + 1
        return {"resultados": resultados, "contagem": contagem}

    # --- Consumo do limpo -----------------------------------------------------------------

    @app.get("/v1/limpos", tags=["consumo"])
    async def limpos(
        desde: int = 0,
        tipo: str | None = None,
        fonte: str | None = None,
        entidade: str | None = None,
        limite: int = Query(100, ge=1, le=1000),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Fila incremental: guarde ``proximo`` e chame de novo com ``desde=proximo``."""
        async with servicos.db.leitura() as conn:
            return await consultas.listar_limpos(
                conn,
                cliente=ident.escopo,
                desde=desde,
                tipo=tipo,
                fonte=fonte,
                entidade=entidade,
                limite=limite,
            )

    @app.get("/v1/entidades", tags=["consumo"])
    async def listar_entidades(
        q: str | None = Query(None, max_length=200, description="CNJ, parte, documento, classe"),
        etiqueta: str | None = None,
        sem_etiqueta: bool = False,
        conflitos: bool = Query(False, description="só entidades com conflito aberto"),
        fonte: str | None = None,
        depois_de: str | None = None,
        limite: int = Query(50, ge=1, le=500),
        ident: Identidade = leitor,
    ) -> dict[str, Any]:
        """Entidades consolidadas, para navegar, filtrar e etiquetar em bloco."""
        async with servicos.db.leitura() as conn:
            return await consultas.listar_entidades(
                conn,
                cliente=ident.escopo,
                q=q,
                etiqueta=etiqueta,
                sem_etiqueta=sem_etiqueta,
                com_conflito=conflitos,
                fonte=fonte,
                depois_de=depois_de,
                limite=limite,
            )

    @app.get("/v1/entidades/{entidade:path}", tags=["consumo"], response_model=None)
    async def entidade(
        entidade: str,
        formato: Literal["json", "md"] = Query(
            "json", description="md: ficha objetiva em Markdown, para pessoas e agentes de IA"
        ),
        ident: Identidade = leitor,
    ) -> dict[str, Any] | PlainTextResponse:
        """A "nota" da entidade: visão consolidada, conflitos e a última versão de cada fonte."""
        async with servicos.db.leitura() as conn:
            nota = await consultas.nota_entidade(
                conn,
                normalizar_entidade(entidade),
                cliente=ident.escopo,
                bib=servicos.biblioteca,
            )
        if not nota["registros"] and not nota.get("pendentes"):
            raise NaoEncontrado("nada publicado para esta entidade")
        if formato == "md":
            return PlainTextResponse(ficha_markdown(nota), media_type="text/markdown")
        return nota

    # --- Organização: etiquetas, visões e conflitos (D-20, D-21) ---------------------------

    @app.post("/v1/etiquetas", tags=["organização"])
    async def etiquetar(corpo: EtiquetagemIn, ident: Identidade = ia) -> dict[str, int]:
        """Aplica (ou remove) etiquetas em bloco. Entidade ainda sem dados pode ser etiquetada."""
        alvo = [normalizar_entidade(e) for e in corpo.entidades]
        async with servicos.db.escrita() as conn:
            n = await conhecimento.etiquetar(
                conn, alvo, corpo.etiquetas, ident.impressao, corpo.remover
            )
        await _auditar(
            servicos,
            ident,
            "desetiquetar" if corpo.remover else "etiquetar",
            ",".join(corpo.etiquetas),
            {"entidades": len(alvo), "alteradas": n},
        )
        return {"alteradas": n}

    @app.get("/v1/etiquetas", tags=["organização"])
    async def listar_etiquetas(_: Identidade = ia) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {"etiquetas": await conhecimento.contar_etiquetas(conn)}

    @app.put("/v1/visoes", tags=["organização"])
    async def visao(corpo: VisaoIn, ident: Identidade = curador) -> dict[str, Any]:
        """Cliente passa a ler (ou deixa de ler) toda entidade com a etiqueta."""
        async with servicos.db.escrita() as conn:
            await conhecimento.definir_visao(conn, corpo.cliente, corpo.etiqueta, corpo.ativa)
        await _auditar(servicos, ident, "visao", corpo.cliente, corpo.model_dump())
        return corpo.model_dump()

    @app.post("/v1/entidades/{entidade}/resolucoes", tags=["organização"])
    async def resolver(entidade: str, corpo: ResolucaoIn, ident: Identidade = ia) -> dict[str, Any]:
        """Decide um conflito: o valor passa a valer na visão consolidada. Fontes não mudam."""
        nome = normalizar_entidade(entidade)
        async with servicos.db.escrita() as conn:
            r = await conhecimento.resolver(
                conn,
                servicos.biblioteca,
                nome,
                corpo.campo,
                corpo.valor,
                ident.impressao,
                corpo.motivo,
            )
        await _auditar(servicos, ident, "resolver", f"{nome}#{corpo.campo}", corpo.model_dump())
        return r

    @app.delete("/v1/entidades/{entidade}/resolucoes/{campo}", tags=["organização"])
    async def desfazer(entidade: str, campo: str, ident: Identidade = ia) -> dict[str, str]:
        nome = normalizar_entidade(entidade)
        async with servicos.db.escrita() as conn:
            await conhecimento.desfazer_resolucao(conn, servicos.biblioteca, nome, campo)
        await _auditar(servicos, ident, "desfazer_resolucao", f"{nome}#{campo}")
        return {"entidade": nome, "campo": campo}

    @app.post("/v1/entidades:reconsolidar", tags=["organização"])
    async def reconsolidar(ident: Identidade = curador) -> dict[str, int]:
        n = await conhecimento.reconsolidar(servicos.db, servicos.biblioteca)
        await _auditar(servicos, ident, "reconsolidar", None, {"entidades": n})
        return {"reconsolidadas": n}

    @app.get("/ui", include_in_schema=False)
    async def ui() -> HTMLResponse:
        """Tela única para curadoria: o token fica no navegador, a página só chama a API."""
        return HTMLResponse(_UI.read_text(encoding="utf-8"))

    @app.get("/v1/chaves/{chave}/versoes", tags=["consumo"])
    async def chave_versoes(chave: str, ident: Identidade = leitor) -> dict[str, Any]:
        from ..chaves import parse_chave

        texto = parse_chave(chave).texto
        async with servicos.db.leitura() as conn:
            itens = await consultas.versoes(conn, texto, cliente=ident.escopo)
        if not itens:
            raise NaoEncontrado("nenhuma versão limpa para esta chave")
        return {"chave": texto, "versoes": itens}

    @app.get("/v1/biblioteca", tags=["biblioteca"])
    async def biblioteca(_: Identidade = leitor) -> dict[str, Any]:
        bib = servicos.biblioteca
        return {
            "tipos": {
                t: {"versao": s.versao, "volateis": s.volateis} for t, s in bib.schemas.items()
            },
            "scripts": [
                {
                    "nome": s.nome,
                    "tipo": s.tipo,
                    "versao": s.versao,
                    "formatos": s.formatos,
                    "motores": s.motores,
                    "prioridade": s.prioridade,
                    "pacote": s.pacote,
                    "sha": s.sha,
                }
                for s in bib.scripts.values()
            ],
        }

    @app.get("/v1/tipos/{tipo}/schema", tags=["biblioteca"])
    async def schema_tipo(tipo: str, _: Identidade = leitor) -> dict[str, Any]:
        schema = servicos.biblioteca.schemas.get(tipo)
        if schema is None:
            raise NaoEncontrado("tipo sem schema")
        return schema.documento

    # --- Pendências (IA, n8n, curador) ----------------------------------------------------

    @app.get("/v1/resumo", tags=["pendências"])
    async def resumo(
        janela_horas: float = Query(24, gt=0, le=24 * 90), _: Identidade = ia
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return await consultas.resumo(conn, int(janela_horas * 3600))

    @app.get("/v1/grupos", tags=["pendências"])
    async def grupos(
        estado: Literal["aberto", "resolvido"] | None = "aberto",
        _: Identidade = ia,
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            return {"grupos": await consultas.listar_grupos(conn, estado)}

    @app.post("/v1/grupos/{grupo_id}/reservar", tags=["pendências"])
    async def reservar(
        grupo_id: int, n: int = Query(10, ge=1, le=100), ident: Identidade = ia
    ) -> dict[str, Any]:
        """Bloco de itens do grupo para tratar fora (IA, n8n), com o schema do tipo."""
        itens = await servicos.pipeline.reservar_externo(grupo_id, n, ident.impressao)
        tipo = itens[0]["tipo"] if itens else None
        schema = servicos.biblioteca.schemas.get(tipo) if tipo else None
        await _auditar(servicos, ident, "reservar", f"grupo:{grupo_id}", {"itens": len(itens)})
        return {
            "itens": itens,
            "schema": schema.documento if schema else None,
            "reservado_por_seconds": settings.reserva_externa_seconds,
        }

    @app.post("/v1/grupos/{grupo_id}/reprocessar", tags=["pendências"])
    async def reprocessar(grupo_id: int, ident: Identidade = curador) -> dict[str, int]:
        n = await servicos.pipeline.reprocessar_pendentes(grupo_id)
        await _auditar(servicos, ident, "reprocessar", f"grupo:{grupo_id}", {"itens": n})
        return {"reprocessados": n}

    @app.get("/v1/brutos/{bruto_id}", tags=["pendências"])
    async def ver_bruto(
        bruto_id: int, conteudo: bool = False, _: Identidade = ia
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            item = await consultas.bruto(conn, bruto_id, conteudo)
        if item is None:
            raise NaoEncontrado("bruto não encontrado")
        return item

    @app.post("/v1/brutos/{bruto_id}/classificacao", tags=["pendências"])
    async def classificar(
        bruto_id: int, corpo: ClassificacaoIn, ident: Identidade = ia
    ) -> dict[str, Any]:
        """Devolve classificado por fora. Passa pelo mesmo schema; conta como intervenção."""
        autor = corpo.autor or ident.impressao.replace("token:", "token-")
        resultado = await servicos.pipeline.classificacao_externa(bruto_id, corpo.dados, autor)
        await _auditar(servicos, ident, "classificacao_externa", f"bruto:{bruto_id}", resultado)
        return resultado

    @app.post("/v1/brutos/{bruto_id}/descartar", tags=["pendências"])
    async def descartar(
        bruto_id: int, corpo: DescarteIn, ident: Identidade = curador
    ) -> dict[str, str]:
        await servicos.pipeline.descartar(bruto_id, corpo.motivo)
        await _auditar(servicos, ident, "descartar", f"bruto:{bruto_id}", {"motivo": corpo.motivo})
        return {"estado": estados.DESCARTADO}

    # --- Administração ----------------------------------------------------------------------

    @app.post("/v1/biblioteca/recarregar", tags=["biblioteca"])
    async def recarregar(ident: Identidade = curador) -> dict[str, Any]:
        """Relê os pacotes (depois de um ``git pull``) sem reiniciar."""
        info = await servicos.recarregar_biblioteca()
        await _auditar(servicos, ident, "recarregar_biblioteca", None, info["scripts_novos"])
        return info

    @app.post("/v1/manutencao", tags=["biblioteca"])
    async def manutencao(ident: Identidade = curador) -> dict[str, Any]:
        resultado = await descartar_corpos(servicos.db)
        await _auditar(servicos, ident, "manutencao", None, resultado)
        return resultado

    @app.get("/v1/auditoria", tags=["biblioteca"])
    async def ver_auditoria(
        limite: int = Query(100, ge=1, le=1000), _: Identidade = curador
    ) -> dict[str, Any]:
        async with servicos.db.leitura() as conn:
            linhas = (
                await conn.execute(select(auditoria).order_by(auditoria.c.id.desc()).limit(limite))
            ).all()
        return {"itens": [dict(linha._mapping) for linha in linhas]}

    return app
