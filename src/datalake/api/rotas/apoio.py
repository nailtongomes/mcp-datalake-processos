"""O que as rotas dividem: o contexto, a auditoria e a versão no ar."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, cast

from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import insert, not_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from ... import __version__, agentes_ia, analises, curadoria, envios, notas, pedidos, telemetria
from ...chaves import chave_pessoa, normalizar_entidade
from ...conhecimento import EXTERNO, etiquetas_da_captura, separar_etiquetas
from ...ingestao import Entrada
from ...schema import auditoria, limpos
from ...servicos import Servicos
from ..auth import Identidade, exigir


def em_jsonl(linhas: AsyncIterator[dict[str, Any]], nome: str, gzip: bool) -> StreamingResponse:
    """Uma linha JSON por item, em streaming: a base inteira não passa pela memória."""

    async def corpo() -> AsyncIterator[bytes]:
        z = analises.Gzip() if gzip else None
        bloco: list[str] = []
        async for item in linhas:
            bloco.append(json.dumps(item, ensure_ascii=False))
            if len(bloco) >= 2000:
                dados = ("\n".join(bloco) + "\n").encode()
                yield z.parte(dados) if z else dados
                bloco = []
        dados = ("\n".join(bloco) + "\n").encode() if bloco else b""
        yield (z.parte(dados) + z.fim()) if z else dados

    arquivo = f"{nome}-{time.strftime('%Y%m%d')}.jsonl{'.gz' if gzip else ''}"
    return StreamingResponse(
        corpo(),
        media_type="application/gzip" if gzip else "application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="{arquivo}"'},
    )


def versao() -> dict[str, str]:
    """Versão do pacote e, na imagem do GHCR, a tag e o commit do build (Dockerfile)."""
    commit = os.environ.get("DATALAKE_IMAGEM_COMMIT", "") or "local"
    return {
        "versao": __version__,
        "imagem": os.environ.get("DATALAKE_IMAGEM_VERSAO", "") or "local",
        "commit": commit[:12],
    }


def versao_em_texto() -> str:
    v = versao()
    return f"v{v['versao']} · {v['imagem']} · {v['commit']}"


def rota_de(request: Request) -> str:
    """O caminho declarado da rota, sem os valores: pode ter CNJ."""
    rota = request.scope.get("route")
    return getattr(rota, "path", None) or "(sem rota)"


def chave_da_pessoa(texto: str) -> str:
    chave = chave_pessoa(texto)
    if chave is None:
        raise ValueError(
            "use CPF ou CNPJ com dígito verificador válido, ou OAB com UF (RN12345); "
            "pode vir com prefixo: cpf:, cnpj:, oab:"
        )
    return chave


async def auditar(
    servicos: Servicos, quem: Identidade, acao: str, alvo: str | None, detalhes: Any = None
) -> None:
    async with servicos.db.escrita() as conn:
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(), quem=quem.impressao, acao=acao, alvo=alvo, detalhes=detalhes
            )
        )


async def conferir_entrega(servicos: Servicos, ident: Identidade, entradas: list[Entrada]) -> None:
    """O agente entrega o que pegou na fila ou, dentro das fontes e do limite dele, o resto. O que
    ele entrega ganha a etiqueta do acesso (D-234): quem a escolheu foi o curador."""
    if ident.agente is None:
        return
    if ident.etiqueta:
        for e in entradas:
            e.etiquetas = [ident.etiqueta, *separar_etiquetas(e.etiquetas)]
    capturas = []
    for e in entradas:
        fonte, _, resto = e.chave.partition(":")
        capturas.append((fonte, normalizar_entidade(resto.rpartition(":")[0]), e.motor))
    async with servicos.db.escrita() as conn:
        await agentes_ia.conferir_entrega(conn, ident.agente, capturas)


async def conferir_etiquetas(servicos: Servicos, ident: Identidade, rotulos: list[str]) -> None:
    """O que um cliente vê é decisão do curador (D-215): o agente lê texto de terceiros, e uma
    frase plantada numa página não pode abrir nem tirar um processo de ninguém."""
    if ident.agente is None or not rotulos:
        return
    async with servicos.db.leitura() as conn:
        abre = await curadoria.clientes_que_veem(conn, rotulos)
    if abre:
        raise HTTPException(
            403,
            f"etiqueta de cliente ({', '.join(sorted(abre))}) muda o que ele vê: só o curador põe "
            "ou tira. Nada foi gravado; deixe o pedido em reportar_problema",
        )


async def conferir_abertura(conn: AsyncConnection, rotulos: list[str], alvo: list[str]) -> None:
    """Mostrar processo a cliente é sempre de propósito (D-252)."""
    if muda := await curadoria.o_que_muda(conn, rotulos, alvo):
        raise HTTPException(
            409, f"{muda}. Nada foi gravado: confira e repita com avisar_clientes=false"
        )


async def usar_envio(
    servicos: Servicos, ident: Identidade, codigo: str | None, entradas: list[Entrada]
) -> None:
    """Põe as capturas na remessa (D-187), que precisa ser de quem entrega e estar aberta."""
    if codigo is None:
        return
    rotulos = {r for e in entradas for r in etiquetas_da_captura(e.etiquetas)[0]}
    async with servicos.db.escrita() as conn:
        await envios.usar(conn, codigo, ident.impressao, sorted(rotulos))
    for e in entradas:
        e.envio = codigo


CACHE_TELEMETRIA = 30  # segundos


class Contexto:
    """Serviços, configuração e as permissões prontas (``ia``, ``curador``...), num lugar só."""

    def __init__(self, servicos: Servicos, medidor: telemetria.Medidor) -> None:
        self.servicos = servicos
        self.settings = servicos.settings
        self.medidor = medidor
        self.indice_perfis: dict[str, Any] = {}  # preenchido depois das rotas
        self.cache_telemetria: dict[str, Any] = {}
        self._cache_devagar: dict[str, Any] = {}
        self._uma_por_vez = asyncio.Lock()  # quem chega junto usa a conta de quem chegou antes
        self._cache_notas: dict[str, Any] = {}
        # Rotas que a próxima tarefa reaproveita; cada assunto põe a sua ao se registrar.
        self.obter: Callable[..., Awaitable[dict[str, Any]]]
        self.recepcao: Any  # o que os softwares mandam: contribuir.py
        self.preparar_reparo: Callable[..., Awaitable[dict[str, Any]]]
        self.pendentes: Callable[..., Awaitable[dict[str, Any]]]
        self.aprovar_segura: Callable[[int, str], Awaitable[dict[str, Any]]]
        self.trava_publicacao = asyncio.Lock()
        self.vaga_avaliacao = asyncio.Lock()  # um script de fora por vez

        self.operacao = self.leitura_operacional("ia")
        self.consulta = self.leitura_operacional("ia", "leitor")
        self.robo = Depends(exigir("robo"))
        self.navegador = Depends(exigir("robo", "ia"))  # o robô consulta onde ir (D-31)
        self.leitor = Depends(exigir("leitor", "ia"))
        self.ia = Depends(exigir("ia"))
        self.curador = Depends(exigir())
        self.todos = Depends(exigir("robo", "leitor", "ia"))

        async def publicar(ident: Identidade = self.curador) -> AsyncIterator[Identidade]:
            async with self.trava_publicacao:
                yield ident

        self.publicador = Depends(publicar)

    def leitura_operacional(self, *papeis: str) -> Any:
        """Os papéis dados e o supervisor, que só lê e deixa rastro na auditoria."""
        autenticar = exigir(*papeis, "supervisor")

        async def verificar(
            request: Request, ident: Identidade = Depends(autenticar)
        ) -> Identidade:
            if ident.papel == "supervisor":
                if request.method != "GET":
                    raise HTTPException(403, "somente leitura")
                grupo = request.query_params.get("grupo_id", "")
                await auditar(
                    self.servicos,
                    ident,
                    "leitura_supervisor",
                    rota_de(request),
                    {
                        "operador": ident.rotulo,
                        "grupo_id": grupo if grupo.isdecimal() else None,
                        "script": request.path_params.get("nome", "")[:120],
                    },
                )
            return ident

        return Depends(verificar)

    async def conferir_entrega(self, ident: Identidade, entradas: list[Entrada]) -> None:
        await conferir_entrega(self.servicos, ident, entradas)

    async def fontes_de_parser(self, nomes: set[str]) -> list[str]:
        """Das ``nomes``, as que são de tribunal ou diário: estão na ordem de prioridade ou já
        tiveram captura lida por parser."""
        achadas = {n for n in nomes if self.servicos.biblioteca.oficial(n)}
        async with self.servicos.db.leitura() as conn:
            for n in nomes - achadas:
                q = select(limpos.c.id).where(
                    limpos.c.chave.between(f"{n}:", f"{n};"),
                    not_(limpos.c.script.startswith(EXTERNO)),
                )
                if await conn.scalar(q.limit(1)):
                    achadas.add(n)
        return sorted(achadas)

    async def usar_envio(
        self, ident: Identidade, codigo: str | None, entradas: list[Entrada]
    ) -> None:
        await usar_envio(self.servicos, ident, codigo, entradas)

    async def reservar(
        self,
        ident: Identidade,
        sistema: str,
        n: int,
        worker: str | None = None,
        pecas: list[str] | None = None,
        tribunais: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Um bloco da fila. O agente pega no próprio nome, nas fontes e no limite dele."""
        a = ident.agente
        async with self.servicos.db.escrita() as conn:
            if a:
                a.conferir_fonte(sistema)
                sobra = await agentes_ia.restam(conn, a)
                if sobra is not None:
                    n = min(n, max(1, sobra))  # sem sobra, ``gastar`` recusa e diz por quê
            itens = await pedidos.reservar(
                conn,
                self.servicos.biblioteca,
                sistema,
                worker if worker and not a else ident.quem,
                n,
                pecas,
                tribunais,
            )
            if a:
                await agentes_ia.gastar(conn, a, "pedidos", len(itens))
        return itens

    async def notas(self, dias: int = 30, fonte: str | None = None) -> dict[str, Any]:
        async with self.servicos.db.leitura() as conn:
            r = await notas.por_fonte(conn, dias, fonte)
        if dias == 30 and fonte is None:
            self._cache_notas = r
        return r

    async def fontes_piorando(self) -> list[dict[str, Any]]:
        """Para a fila do dia, que o painel pede a toda hora: vale por 10 minutos."""
        async with self._uma_por_vez:
            r = self._cache_notas
            if not r or time.time() - r["consultado_em"] > 600:
                r = await self.notas()
        return [i for i in r["itens"] if i["piorou"]]

    async def retrato(self) -> dict[str, Any]:
        """A telemetria do momento, com cache curto."""
        async with self._uma_por_vez:
            return dict(await self._retrato())

    async def _retrato(self) -> dict[str, Any]:
        agora, cache = time.time(), self.cache_telemetria
        if cache and agora - cache["em"] < CACHE_TELEMETRIA:
            return cast(dict[str, Any], cache["retrato"])
        async with self.servicos.db.leitura() as conn:
            if not self._cache_devagar or agora - self._cache_devagar["em"] > 600:
                self._cache_devagar.update(
                    em=agora, dados=await telemetria.que_muda_devagar(conn, agora)
                )
            retrato = await telemetria.coletar(
                conn,
                self.settings,
                self.servicos.biblioteca,
                self.medidor,
                agora,
                self._cache_devagar["dados"],
            )
        retrato["melhorias"] = telemetria.melhorias(retrato, agora)
        retrato["estado"] = telemetria.estado_geral(retrato["melhorias"])
        cache.update(em=agora, retrato=retrato)
        return retrato
