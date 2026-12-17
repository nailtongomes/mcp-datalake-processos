"""Camada de conhecimento: entidade consolidada, etiquetas, visões e resoluções (D-20, D-21)."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from .biblioteca import Biblioteca
from .consolidacao import Registro, comparavel, consolidar, resumo, texto_busca, ultimo_evento
from .db import Database
from .schema import acessos, entidades, etiquetas, limpos, resolucoes, visoes

EXTERNO = "externo:"  # prefixo do "script" de quem publicou por fora (D-12, D-24)
ETIQUETA = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,79}$")


def normalizar_etiqueta(texto: str) -> str:
    etiqueta = texto.strip().lower()
    if not ETIQUETA.match(etiqueta):
        raise ValueError(f"etiqueta inválida: {texto!r} (use [a-z0-9._:-], até 80 caracteres)")
    return etiqueta


def escopo_limpos(cliente: str | None) -> ColumnElement[bool] | None:
    """``None``: sem filtro. Cliente lê chaves liberadas (D-11) e entidades das suas visões."""
    if cliente is None:
        return None
    por_etiqueta = (
        select(etiquetas.c.entidade)
        .join(visoes, visoes.c.etiqueta == etiquetas.c.etiqueta)
        .where(visoes.c.cliente == cliente)
    )
    return or_(
        limpos.c.chave.in_(select(acessos.c.chave).where(acessos.c.cliente == cliente)),
        limpos.c.entidade.in_(por_etiqueta),
    )


async def registros_atuais(
    conn: AsyncConnection, entidade: str, cliente: str | None = None
) -> list[Registro]:
    """A última versão limpa de cada chave da entidade (dentro do escopo do cliente)."""
    ultimas = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .where(limpos.c.entidade == entidade)
        .group_by(limpos.c.chave)
        .subquery()
    )
    q = select(
        limpos.c.chave,
        limpos.c.fonte,
        limpos.c.tipo,
        limpos.c.dados,
        limpos.c.publicado_em,
        limpos.c.script,
    ).join(ultimas, and_(ultimas.c.chave == limpos.c.chave, ultimas.c.versao == limpos.c.versao))
    if (escopo := escopo_limpos(cliente)) is not None:
        q = q.where(escopo)
    return [
        Registro(
            r.chave,
            r.fonte,
            r.tipo,
            r.dados,
            r.publicado_em,
            externo=str(r.script or "").startswith(EXTERNO),
        )
        for r in (await conn.execute(q)).all()
    ]


async def _resolucoes(conn: AsyncConnection, entidade: str) -> dict[str, dict[str, Any]]:
    linhas = (await conn.execute(select(resolucoes).where(resolucoes.c.entidade == entidade))).all()
    return {r.campo: dict(r._mapping) for r in linhas}


async def consolidar_entidade(
    conn: AsyncConnection, entidade: str, bib: Biblioteca, cliente: str | None = None
) -> dict[str, Any]:
    """Cálculo na hora (para o leitor, que só pode ver o consolidado do que lhe é liberado)."""
    registros = await registros_atuais(conn, entidade, cliente)
    return consolidar(registros, bib, await _resolucoes(conn, entidade))


async def atualizar_entidade(conn: AsyncConnection, entidade: str, bib: Biblioteca) -> None:
    """Recalcula e grava a visão materializada. Chamado na mesma transação da publicação."""
    registros = await registros_atuais(conn, entidade)
    if not registros:
        await conn.execute(delete(entidades).where(entidades.c.entidade == entidade))
        return
    consolidado = consolidar(registros, bib, await _resolucoes(conn, entidade))
    res = resumo(consolidado, bib)
    sha = hashlib.sha256(
        json.dumps(consolidado, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()[:16]
    antes = (
        await conn.execute(
            select(entidades.c.consolidado_sha, entidades.c.mudou_em).where(
                entidades.c.entidade == entidade
            )
        )
    ).first()
    agora = time.time()
    mudou = antes is None or antes.consolidado_sha != sha or antes.mudou_em is None
    valores = {
        "consolidado": consolidado,
        "fontes": consolidado["fontes"],
        "tipos": sorted({r.tipo for r in registros}),
        "registros": len(registros),
        "conflitos": len(consolidado["conflitos"]),
        "busca": texto_busca(consolidado),
        "regras_sha": bib.regras_sha,
        "atualizado_em": agora,
        "resumo": res,
        "ultimo_evento": ultimo_evento(res),
        "consolidado_sha": sha,
        # Regra nova que muda o consolidado também conta como mudança: o que se lê mudou.
        "mudou_em": agora if mudou or antes is None else antes.mudou_em,
    }
    stmt = sqlite_insert(entidades).values(entidade=entidade, **valores)
    await conn.execute(stmt.on_conflict_do_update(index_elements=["entidade"], set_=valores))


async def reconsolidar(db: Database, bib: Biblioteca, lote: int = 200) -> int:
    """Entidades calculadas com regras antigas (outro ``regras_sha``) são recalculadas.

    Em lotes curtos, cada um na sua transação, para não segurar a fila de escrita.
    """
    total = 0
    sha = bib.regras_sha
    while True:
        async with db.escrita() as conn:
            pendentes = (
                await conn.execute(
                    select(entidades.c.entidade)
                    .where(or_(entidades.c.regras_sha != sha, entidades.c.resumo.is_(None)))
                    .limit(lote)
                )
            ).scalars()
            nomes = list(pendentes)
            for nome in nomes:
                await atualizar_entidade(conn, nome, bib)
        total += len(nomes)
        if len(nomes) < lote:
            return total


# --- Etiquetas e visões -----------------------------------------------------------------------


async def etiquetar(
    conn: AsyncConnection,
    entidades_alvo: Iterable[str],
    etiquetas_alvo: Iterable[str],
    autor: str,
    remover: bool = False,
) -> int:
    alvo = sorted(set(entidades_alvo))
    rotulos = sorted({normalizar_etiqueta(e) for e in etiquetas_alvo})
    if not alvo or not rotulos:
        return 0
    if remover:
        res = await conn.execute(
            delete(etiquetas).where(
                etiquetas.c.entidade.in_(alvo), etiquetas.c.etiqueta.in_(rotulos)
            )
        )
        return res.rowcount or 0
    agora = time.time()
    linhas = [
        {"entidade": e, "etiqueta": r, "autor": autor, "criado_em": agora}
        for e in alvo
        for r in rotulos
    ]
    res = await conn.execute(sqlite_insert(etiquetas).on_conflict_do_nothing(), linhas)
    return res.rowcount or 0


async def etiquetas_de(conn: AsyncConnection, nomes: list[str]) -> dict[str, list[str]]:
    saida: dict[str, list[str]] = {n: [] for n in nomes}
    if not nomes:
        return saida
    linhas = await conn.execute(
        select(etiquetas.c.entidade, etiquetas.c.etiqueta)
        .where(etiquetas.c.entidade.in_(nomes))
        .order_by(etiquetas.c.etiqueta)
    )
    for e, r in linhas.all():
        saida[e].append(r)
    return saida


async def contar_etiquetas(conn: AsyncConnection) -> list[dict[str, Any]]:
    linhas = await conn.execute(
        select(etiquetas.c.etiqueta, func.count().label("entidades"))
        .group_by(etiquetas.c.etiqueta)
        .order_by(etiquetas.c.etiqueta)
    )
    clientes: dict[str, list[str]] = {}
    for c, r in (await conn.execute(select(visoes.c.cliente, visoes.c.etiqueta))).all():
        clientes.setdefault(r, []).append(c)
    return [
        {
            "etiqueta": r.etiqueta,
            "entidades": r.entidades,
            "clientes": sorted(clientes.get(r.etiqueta, [])),
        }
        for r in linhas.all()
    ]


async def definir_visao(conn: AsyncConnection, cliente: str, etiqueta: str, ativa: bool) -> None:
    etiqueta = normalizar_etiqueta(etiqueta)
    if ativa:
        await conn.execute(
            sqlite_insert(visoes)
            .values(cliente=cliente, etiqueta=etiqueta, criado_em=time.time())
            .on_conflict_do_nothing()
        )
    else:
        await conn.execute(
            delete(visoes).where(visoes.c.cliente == cliente, visoes.c.etiqueta == etiqueta)
        )


# --- Resoluções -------------------------------------------------------------------------------


async def resolver(
    conn: AsyncConnection,
    bib: Biblioteca,
    entidade: str,
    campo: str,
    valor: Any,
    autor: str,
    motivo: str | None,
) -> dict[str, Any]:
    """Fixa o valor de um campo. Guarda os valores que as fontes traziam na hora: se aparecer
    um valor novo depois, o conflito volta para a fila em vez de ficar escondido."""
    registros = await registros_atuais(conn, entidade)
    atual = consolidar(registros, bib)
    info = atual["campos"].get(campo)
    if info is None:
        raise ValueError(f"o campo {campo!r} não existe na visão consolidada desta entidade")
    vistos = sorted(
        {comparavel(info["valor"])} | {comparavel(a["valor"]) for a in info["alternativas"]}
    )
    valores = {
        "valor": valor,
        "valores_vistos": vistos,
        "autor": autor,
        "motivo": motivo,
        "criado_em": time.time(),
    }
    stmt = sqlite_insert(resolucoes).values(entidade=entidade, campo=campo, **valores)
    await conn.execute(
        stmt.on_conflict_do_update(index_elements=["entidade", "campo"], set_=valores)
    )
    await atualizar_entidade(conn, entidade, bib)
    return {"entidade": entidade, "campo": campo, "valor": valor}


async def desfazer_resolucao(
    conn: AsyncConnection, bib: Biblioteca, entidade: str, campo: str
) -> None:
    await conn.execute(
        delete(resolucoes).where(resolucoes.c.entidade == entidade, resolucoes.c.campo == campo)
    )
    await atualizar_entidade(conn, entidade, bib)
