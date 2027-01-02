"""Tirar da base o que não devia estar nela: um arquivo avulso ou um processo inteiro (D-276).

O arquivo errado que virou ficha sai com o que trouxe, e a ficha é refeita com as outras capturas.
Mandado de novo, entra como novo. O processo retirado a pedido some com tudo o que é dele e o número
fica guardado, para que robô, relação, pedido e contribuição não o tragam de volta.

Sem ``aplicar``, as duas só dizem o que sairia: fazem a conta de verdade e desfazem a transação.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import arquivo_frio, estados
from .biblioteca import Biblioteca
from .conhecimento import atualizar_entidade
from .db import Database, inserir
from .envios import apagar, soltar
from .erros import Conflito, NaoEncontrado
from .executor import Executor
from .fiscal import CRITERIOS
from .reanalise import reanalisar
from .schema import (
    acervo,
    acessos,
    acompanhamentos,
    anotacoes,
    auditoria,
    brutos,
    conferencias,
    contatos,
    controles,
    correcoes,
    entidades,
    etiquetas,
    etiquetas_retiradas,
    eventos,
    leituras,
    ligacoes_decididas,
    pedidos,
    releituras,
    resolucoes,
    respostas,
    retirados,
    sinais,
    solicitacoes,
    tarefas,
)

_LENDO = (estados.RECEBIDO, estados.CLASSIFICANDO)
# O que é do processo e não sai junto com as capturas nem com a ficha.
_DELE = (
    *(etiquetas, etiquetas_retiradas, anotacoes, resolucoes, contatos, pedidos, respostas),
    *(sinais, acompanhamentos, controles, releituras, ligacoes_decididas, leituras, correcoes),
    conferencias,
)


async def _conteudo(conn: AsyncConnection, nome: str) -> dict[str, Any]:
    """Quanto a ficha tem: para comparar antes e depois."""
    q = select(entidades.c.resumo).where(entidades.c.entidade == nome)
    r = (await conn.execute(q)).scalar_one_or_none() or {}
    partes = len(r.get("partes") or [])
    listas = {k: n for k, n in (r.get("contagens") or {}).items() if n and k != "marcos"}
    return {"campos": len(r.get("campos") or {}), "partes": partes, **listas}


def _sai(antes: dict[str, int], depois: dict[str, int]) -> dict[str, int]:
    return {k: n - depois.get(k, 0) for k, n in antes.items() if n > depois.get(k, 0)}


async def _registrar(
    conn: AsyncConnection, autor: str, acao: str, alvo: str, detalhes: dict[str, Any]
) -> None:
    valores = {"quando": time.time(), "quem": autor, "acao": acao, "alvo": alvo}
    await conn.execute(insert(auditoria).values(**valores, detalhes=detalhes))


async def tirar_arquivo(
    db: Database,
    bib: Biblioteca,
    executor: Executor,
    bruto_id: int,
    *,
    motivo: str,
    autor: str,
    aplicar: bool,
) -> dict[str, Any]:
    b = brutos.c
    async with db.escrita() as conn:
        colunas = (b.entidade, b.chave, b.estado, b.recebido_em)
        x = (await conn.execute(select(*colunas).where(b.id == bruto_id))).first()
        if x is None:
            raise NaoEncontrado("arquivo não encontrado")
        if x.estado in _LENDO:
            raise Conflito("este arquivo ainda está sendo lido: tente em instantes")
        if x.estado not in estados.TRATADOS:
            raise Conflito("este arquivo não entrou em ficha: descarte-o em Pendências")
        antes = await _conteudo(conn, x.entidade)
        refazer, grupos, corpos = await apagar(conn, x.entidade, b.id == bruto_id, x.recebido_em)
        await atualizar_entidade(conn, x.entidade, bib, silencioso=True)
        depois = await _conteudo(conn, x.entidade)
        some = not depois["campos"] and not await conn.scalar(
            select(func.count()).where(entidades.c.entidade == x.entidade)
        )
        saida = {
            "bruto_id": bruto_id,
            "chave": x.chave,
            "entidade": x.entidade,
            "sai": _sai(antes, depois),
            "processo_some": some,
            # A ficha é lida de novo das capturas que ficam: algum item pode voltar por elas.
            "ficha_refeita": refazer,
            "aplicado": aplicar,
        }
        if not aplicar:
            await conn.rollback()
            return saida
        await soltar(conn, grupos, corpos)
        detalhes = {"motivo": motivo, "bruto_id": bruto_id, "sai": saida["sai"]}
        await _registrar(conn, autor, "tirar_arquivo", x.chave, detalhes)
    if refazer:
        feito = await reanalisar(db, bib, executor, x.entidade, aplicar=True, quem=autor)
        saida["incompleta"] = bool(feito["resumo"]["incompleta"])
        async with db.leitura() as conn:
            saida["sai"] = _sai(antes, await _conteudo(conn, x.entidade))
    return saida


async def retirar(
    db: Database, bib: Biblioteca, nome: str, *, motivo: str, autor: str, aplicar: bool
) -> dict[str, Any]:
    b = brutos.c
    async with db.escrita() as conn:
        if await conn.scalar(select(retirados.c.quando).where(retirados.c.entidade == nome)):
            raise Conflito(f"{nome} já foi retirado")
        antes = await _conteudo(conn, nome)
        capturas = await conn.scalar(select(func.count()).where(b.entidade == nome)) or 0
        rotulos = select(etiquetas.c.etiqueta).where(etiquetas.c.entidade == nome)
        saida: dict[str, Any] = {
            "entidade": nome,
            "capturas": capturas,
            "sai": {k: n for k, n in antes.items() if n},
            "etiquetas": sorted((await conn.execute(rotulos)).scalars()),
            "aplicado": aplicar,
        }
        if not aplicar:
            await conn.rollback()
            return saida
        chaves = list(await conn.scalars(select(b.chave).where(b.entidade == nome).distinct()))
        _, grupos, corpos = await apagar(conn, nome, b.entidade == nome, 0)
        for tabela in _DELE:
            await conn.execute(delete(tabela).where(tabela.c.entidade == nome))
        await conn.execute(delete(solicitacoes).where(solicitacoes.c.numero == nome))
        await conn.execute(delete(acervo).where(acervo.c.numero == nome))
        dele = [f"leitura:{nome}", *(f"fiscal:{por}:{nome}" for por in CRITERIOS)]
        await conn.execute(delete(tarefas).where(tarefas.c.chave.in_(dele)))
        await conn.execute(delete(ligacoes_decididas).where(ligacoes_decididas.c.ligado == nome))
        await conn.execute(delete(acessos).where(acessos.c.chave.in_(chaves)))
        await atualizar_entidade(conn, nome, bib)
        # O histórico conta o que o processo tinha; só a saída fica, para quem o acompanha.
        e = eventos.c
        await conn.execute(delete(eventos).where(e.entidade == nome, e.tipo != "processo_removido"))
        await soltar(conn, grupos, corpos)
        valores = {"entidade": nome, "motivo": motivo, "quem": autor, "quando": time.time()}
        await conn.execute(inserir(conn, retirados).values(**valores))
        detalhes = {"motivo": motivo, "capturas": capturas}
        await _registrar(conn, autor, "retirar_processo", nome, detalhes)
        usados = set(
            (await conn.execute(select(b.hash_bruto).where(b.hash_bruto.in_(corpos)))).scalars()
        )
    await asyncio.to_thread(db.auxiliar.esquecer, nome)
    if base := db.settings.arquivo_frio:
        await asyncio.to_thread(_apagar_frios, Path(str(base)), set(corpos) - usados)
    return saida


def _apagar_frios(base: Path, hashes: set[str]) -> None:
    for h in hashes:
        if arquivo := arquivo_frio.localizar(base, h):
            with suppress(OSError):
                arquivo.unlink()
