"""Pedir e receber numa chamada (D-115), o que falta (D-116) e manter atualizado (D-117)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import (
    acompanhar,
    agentes_ia,
    conhecimento,
    consultas,
    controles,
    entrega,
    faltas,
    leitura,
    pedidos,
)
from ..analises import Filtro
from ..chaves import normalizar_entidade
from ..entender import Numeros, Pecas
from ..ficha import ficha_markdown
from ..pipeline import NaoEncontrado
from ..servicos import Servicos
from ..simples import ficha_simples
from ..sintese import sintese
from .auth import Identidade, exigir
from .compartilhar import ATALHOS, VALE_PADRAO, Pedida, cnj_invalido

log = logging.getLogger(__name__)

MAX_NUMEROS = 100  # o mesmo de pedir em lote: quem tem uma planilha usa a mesma lista nos dois
TETO = 120_000  # caracteres de ficha por resposta; o que passar fica em ``faltam``
VARRER_A_CADA = 3_600
ESPERANDO = (entrega.CAPTURANDO, entrega.EM_ANALISE)


class Obter(Pedida):
    pedir: bool = Field(
        default=True, description="false: só lê; o que falta volta como nao_pedido, sem ir à fila"
    )
    numeros: Numeros = Field(
        min_length=1, max_length=MAX_NUMEROS, description="CNJs, com ou sem pontuação"
    )
    formato: Literal["simples", "md", "sintese", "resumo", "nenhum"] = Field(
        default="simples", description="como vem a ficha; nenhum: só a situação"
    )
    teto: int = Field(
        default=TETO,
        ge=1_000,
        le=TETO,
        description="caracteres de ficha nesta resposta; o que passar volta em faltam",
    )


class ManterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    etiqueta: str | None = Field(default=None, max_length=80)
    numero: str | None = Field(default=None, max_length=60)
    dias: int = Field(ge=1, le=365, description="captura de novo a cada N dias")
    pecas: Pecas = Field(default_factory=lambda: ["dados"], min_length=1, max_length=6)
    simular: bool = Field(default=False, description="só diz o peso da regra na fila")

    @model_validator(mode="after")
    def _um_alvo(self) -> ManterIn:
        if bool(self.etiqueta) == bool(self.numero):
            raise ValueError("diga etiqueta ou numero, um dos dois")
        return self


async def laco(servicos: Servicos, parar: asyncio.Event) -> None:
    """Uma varredura por hora. Erro numa volta não derruba as próximas."""
    while not parar.is_set():
        try:
            if await controles.varrer(servicos.db, servicos.biblioteca):
                servicos.sinal_pedidos.avisar()
        except Exception:
            log.exception("falha ao pedir os processos de controle")
        try:
            feitos = await acompanhar.varrer(servicos.db, servicos.biblioteca)
            if any(feitos.values()):
                log.info("manter atualizado: %s", feitos)
                servicos.sinal_pedidos.avisar()
        except Exception:
            log.exception("falha ao manter atualizado")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), VARRER_A_CADA)


def registrar(
    app: FastAPI,
    servicos: Servicos,
    solicitar: Callable[[Identidade, str, Pedida], Awaitable[dict[str, Any]]],
    auditar: Callable[..., Awaitable[None]],
) -> Callable[[str, Obter, Identidade], Awaitable[dict[str, Any]]]:
    """Devolve ``um``: o mesmo pedido de um processo, para quem o faz junto com outra coisa."""
    db = servicos.db  # a biblioteca é trocada ao vivo: sempre servicos.biblioteca

    def prazo(peca: str, corpo: Obter) -> float:
        """Desde quando o que a base tem serve de resposta."""
        vale = corpo.vale(peca)
        return 0.0 if vale is None else time.time() - float(vale)

    async def estado_das_pecas(
        conn: AsyncConnection, nome: str, pecas: list[str], corpo: Obter, ident: Identidade
    ) -> tuple[bool, dict[str, dict[str, Any] | None]]:
        """(visível, peça -> situação). Peça com ``None`` ainda precisa ser pedida."""
        visivel = ident.escopo is None or await conhecimento.visivel(conn, nome, ident.escopo)
        feitos = (await entrega.ultimos(conn, [nome], ident.escopo)).get(nome, {})
        andamento: entrega.Fila | None = None
        saida: dict[str, dict[str, Any] | None] = {}
        for peca in pecas:
            ultimo = feitos.get(peca)
            novo = [pedidos.Novo(nome, peca)]
            desde = prazo(peca, corpo)
            s = None
            if ultimo is not None:
                s, _ = entrega.situacao(ultimo["estado"], ultimo["captura"], visivel)
            # Quem pediu captura nova espera por ela, mesmo que a base tenha uma recente.
            if (
                s not in ESPERANDO
                and visivel
                and not await pedidos.vencidos(conn, servicos.biblioteca, novo, desde)
            ):
                saida[peca] = {"peca": peca, "situacao": entrega.PRONTO}
                continue
            if ultimo is None:
                saida[peca] = None
                continue
            # Falhou há pouco: repetir a consulta não pode virar um pedido novo a cada volta.
            recente = ultimo["mudou_em"] >= max(desde, time.time() - VALE_PADRAO)
            if s == entrega.PRONTO or (s == entrega.NAO_DEU and not recente):
                saida[peca] = None
                continue
            if andamento is None:
                andamento = await entrega.fila_agora(conn)
            saida[peca] = entrega.descrever(
                peca,
                ultimo["estado"],
                ultimo["captura"],
                ultimo["criado_em"],
                andamento,
                sistema=ultimo["sistema"],
                tribunal=ultimo["tribunal"],
                liberado=visivel,
            )
        return visivel, saida

    async def pedir(nome: str, faltando: list[str], corpo: Obter, ident: Identidade) -> str | None:
        """Põe na fila o que falta, pelo caminho de quem pede. Devolve um aviso, se houver."""
        if ident.escopo is None:
            async with db.escrita() as conn:
                r = await pedidos.criar(
                    conn,
                    servicos.biblioteca,
                    [pedidos.Novo(nome, p) for p in faltando],
                    ident.impressao,
                )
                if ident.agente:
                    await agentes_ia.gastar(conn, ident.agente, "solicitados", r["criados"])
            servicos.sinal_pedidos.avisar()
            return None
        r = await solicitar(
            ident,
            nome,
            Pedida(
                pecas=faltando, **corpo.model_dump(include={"etiqueta", "atualizar", "max_dias"})
            ),
        )
        return r.get("aviso")

    async def ficha(conn: AsyncConnection, nome: str, formato: str, ident: Identidade) -> Any:
        if formato == "nenhum":
            return None
        if formato == "resumo":
            return (await leitura.resumos(conn, [nome], ident.escopo)).get(nome)
        nota = await consultas.nota_entidade(
            conn, nome, cliente=ident.escopo, bib=servicos.biblioteca
        )
        if not nota.get("consolidado"):
            return None
        nota["confianca"] = await leitura.confianca_da_nota(conn, nota, ident.escopo)
        nota["falta"] = faltas.da_ficha(nota)
        if formato == "sintese":
            return sintese(nota)
        return ficha_markdown(nota) if formato == "md" else ficha_simples(nota)

    async def na_base(nome: str, ident: Identidade) -> dict[str, Any]:
        async with db.leitura() as conn:
            return await leitura.resumos(conn, [nome], ident.escopo)

    async def um(
        texto: str, corpo: Obter, ident: Identidade, pecas: list[str] | None = None
    ) -> dict[str, Any]:
        pecas = pecas or corpo.pecas_do_catalogo(servicos.biblioteca.pecas)
        nome = normalizar_entidade(texto)
        if motivo := cnj_invalido(nome):
            return {"numero": texto[:60], "situacao": "invalido", "motivo": motivo}
        aviso = None
        await servicos.trazer(nome, ident.escopo)
        async with db.leitura() as conn:
            visivel, estado = await estado_das_pecas(conn, nome, pecas, corpo, ident)
        faltando = [
            p
            for p, e in estado.items()
            if e is None or (corpo.atualizar and e["situacao"] not in ESPERANDO)
        ]
        restrito, recusa = False, ""
        pode = ident.escopo is None or ident.solicitar
        if faltando and visivel and not corpo.atualizar:
            curto = (await na_base(nome, ident)).get(nome)
            restrito = curto is not None and curto["confianca"]["situacao"] == leitura.RESTRITO
        if faltando and corpo.pedir and not restrito and pode:
            try:
                aviso = await pedir(nome, faltando, corpo, ident)
            except HTTPException as exc:  # falta dizer a etiqueta: só este processo fica sem pedido
                recusa = str(exc.detail)
            async with db.leitura() as conn:
                visivel, estado = await estado_das_pecas(conn, nome, pecas, corpo, ident)
        negado = {
            "situacao": entrega.NAO_DEU,
            "motivo": "segredo de justiça: só o número e a origem são conhecidos"
            if restrito
            else recusa or "este token não pede captura: fale com quem o forneceu",
        }
        if not corpo.pedir and pode and not restrito:
            tem = visivel and nome in await na_base(nome, ident)
            negado = {
                "situacao": entrega.NAO_PEDIDO,
                "motivo": "a captura que há é antiga ou não trouxe isto"
                if tem
                else "ainda não há captura para este acesso",
            }
        itens = [e or {"peca": p, **negado} for p, e in estado.items()]
        saida: dict[str, Any] = {
            "numero": nome,
            "situacao": entrega.do_conjunto(i["situacao"] for i in itens),
            "pedidos": itens,
        }
        if saida["situacao"] == entrega.NAO_PEDIDO:
            async with db.leitura() as conn:
                feitos = (await entrega.ultimos(conn, [nome], ident.escopo)).get(nome, {})
            saida["outros_pedidos"] = [
                p
                for p, u in feitos.items()
                if entrega.situacao(u["estado"], u["captura"], visivel)[0] in ESPERANDO
            ]
        if aviso:
            saida["aviso"] = aviso
        if visivel:
            async with db.leitura() as conn:
                if (conteudo := await ficha(conn, nome, corpo.formato, ident)) is not None:
                    saida["ficha"] = conteudo
        return saida

    @app.post("/v1/processos", tags=["consumo"], response_model=None)
    async def obter_processos(
        corpo: Obter, ident: Identidade = Depends(exigir("leitor", "ia"))
    ) -> JSONResponse:
        """Quero estes processos: ``{"numeros": ["0801234-12.2024.8.20.0001"]}``.

        O que está em dia vem na hora; o que falta ou envelheceu é pedido aos robôs e a resposta
        diz ``capturando``, com o tempo típico. A ficha que já existe vem junto, mesmo enquanto a
        nova não chega. Repetir a chamada é a forma de acompanhar: não cria pedido novo, nem para
        o que não deu nos últimos 7 dias (``atualizar=true`` insiste). Com ``pedir=false`` ela só
        lê: o que falta volta como ``nao_pedido`` (D-143)."""
        if ident.escopo is None and corpo.etiqueta:
            raise HTTPException(422, "etiqueta é para o token de cliente; use POST /v1/etiquetas")
        pecas = corpo.pecas_do_catalogo(servicos.biblioteca.pecas) or list(ATALHOS["dados"])
        itens: list[dict[str, Any]] = []
        faltam: list[str] = []
        gasto = 0
        contagem: dict[str, int] = {}
        for texto in dict.fromkeys(n.strip() for n in corpo.numeros):
            item = await um(texto, corpo, ident, pecas)
            if "ficha" in item:
                tamanho = len(json.dumps(item["ficha"], ensure_ascii=False, default=str))
                if gasto and gasto + tamanho > min(corpo.teto, TETO):
                    del item["ficha"]
                    faltam.append(item["numero"])
                gasto += tamanho
            itens.append(item)
            contagem[item["situacao"]] = contagem.get(item["situacao"], 0) + 1
        return JSONResponse({"contagem": contagem, "itens": itens, "faltam": faltam})

    @app.get("/v1/faltas", tags=["consumo"])
    async def o_que_falta(
        etiqueta: str | None = None, ident: Identidade = Depends(exigir("leitor", "ia"))
    ) -> dict[str, Any]:
        """Quantos processos estão sem cada dado, na carteira ou na etiqueta, e em quantos vale
        pedir. A lista sai em ``GET /v1/entidades?falta=<codigo>``."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return await faltas.da_carteira(conn, Filtro(etiqueta=etiqueta), ident.escopo)

        return await db.num_passo(ler)

    # --- Manter atualizado --------------------------------------------------------------------

    @app.get("/v1/acompanhamentos", tags=["pedidos"])
    async def listar_acompanhamentos(_: Identidade = Depends(exigir("ia"))) -> dict[str, Any]:
        """As regras de recaptura e o peso de cada uma na fila."""

        async def ler(conn: AsyncConnection) -> dict[str, Any]:
            return {"itens": await acompanhar.listar(conn)}

        return await db.num_passo(ler)

    @app.put("/v1/acompanhamentos", tags=["pedidos"])
    async def manter_atualizado(
        corpo: ManterIn, ident: Identidade = Depends(exigir("ia"))
    ) -> dict[str, Any]:
        """Recaptura a cada N dias um processo ou tudo o que tiver a etiqueta, inclusive o que a
        ganhar depois. ``simular`` diz quantos pedidos por dia isso cria, sem gravar. Uma regra
        por alvo: enviar de novo muda o prazo."""
        pecas = Pedida(pecas=corpo.pecas).pecas_do_catalogo(servicos.biblioteca.pecas)
        etiqueta = conhecimento.normalizar_etiqueta(corpo.etiqueta) if corpo.etiqueta else None
        numero = normalizar_entidade(corpo.numero) if corpo.numero else None
        if numero and (motivo := cnj_invalido(numero)):
            raise HTTPException(422, motivo)
        async with db.leitura() as conn:
            peso = await acompanhar.previsto(conn, etiqueta, numero, corpo.dias, len(pecas))
        saida = {
            "etiqueta": etiqueta,
            "numero": numero,
            "dias": corpo.dias,
            "pecas": pecas,
            **peso,
            "simulado": corpo.simular,
        }
        if corpo.simular:
            return saida
        async with db.escrita() as conn:
            codigo = await acompanhar.definir(
                conn,
                etiqueta=etiqueta,
                numero=numero,
                dias=corpo.dias,
                pecas=pecas,
                autor=ident.impressao,
            )
        feitos = await acompanhar.varrer(db, servicos.biblioteca, codigo)
        servicos.sinal_pedidos.avisar()
        await auditar(servicos, ident, "manter_atualizado", etiqueta or numero, peso)
        return {"id": codigo, **saida, "pedidos_agora": sum(feitos.values())}

    @app.delete("/v1/acompanhamentos/{codigo}", tags=["pedidos"])
    async def parar_de_atualizar(
        codigo: int, ident: Identidade = Depends(exigir("ia"))
    ) -> dict[str, Any]:
        """Para de recapturar. O que já está na fila continua."""
        async with db.escrita() as conn:
            alvo = await acompanhar.remover(conn, codigo)
        if alvo is None:
            raise NaoEncontrado("regra não encontrada")
        await auditar(servicos, ident, "parar_de_atualizar", alvo)
        return {"removido": codigo, "alvo": alvo}

    return um
