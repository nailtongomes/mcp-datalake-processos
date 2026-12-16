"""Leituras: consumo do limpo, nota da entidade, pendências e resumo (D-11, D-13)."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados
from .pipeline import carregar_corpo
from .schema import acessos, brutos, grupos, limpos


def _escopo(cliente: str | None) -> ColumnElement[bool] | None:
    """``None``: sem filtro (curador, ia). Com cliente: só chaves liberadas para ele."""
    if cliente is None:
        return None
    return limpos.c.chave.in_(select(acessos.c.chave).where(acessos.c.cliente == cliente))


def _ref_bruto(linha: Any) -> dict[str, Any]:
    return {
        "id": linha.bruto_id,
        "hash": linha.hash_bruto,
        "origem": linha.origem,
        "trecho": linha.trecho,
        "capturado_em": linha.capturado_em,
        "corpo_disponivel": linha.corpo_descartado_em is None,
    }


_COLS_LIMPO = (
    limpos.c.id,
    limpos.c.chave,
    limpos.c.fonte,
    limpos.c.entidade,
    limpos.c.tipo,
    limpos.c.versao,
    limpos.c.schema_versao,
    limpos.c.dados,
    limpos.c.hash_limpo,
    limpos.c.script,
    limpos.c.script_versao,
    limpos.c.publicado_em,
    limpos.c.bruto_id,
    brutos.c.hash_bruto,
    brutos.c.origem,
    brutos.c.trecho,
    brutos.c.capturado_em,
    brutos.c.corpo_descartado_em,
)


def _limpo(linha: Any) -> dict[str, Any]:
    return {
        "id": linha.id,
        "chave": linha.chave,
        "fonte": linha.fonte,
        "entidade": linha.entidade,
        "tipo": linha.tipo,
        "versao": linha.versao,
        "schema_versao": linha.schema_versao,
        "dados": linha.dados,
        "hash_limpo": linha.hash_limpo,
        "script": {"nome": linha.script, "versao": linha.script_versao},
        "publicado_em": linha.publicado_em,
        "bruto": _ref_bruto(linha),
    }


async def listar_limpos(
    conn: AsyncConnection,
    *,
    cliente: str | None,
    desde: int = 0,
    tipo: str | None = None,
    fonte: str | None = None,
    entidade: str | None = None,
    limite: int = 100,
) -> dict[str, Any]:
    """Fila incremental para jobs: guarde ``proximo`` e peça ``desde=proximo`` na próxima vez."""
    q = (
        select(*_COLS_LIMPO)
        .join(brutos, brutos.c.id == limpos.c.bruto_id)
        .where(limpos.c.id > desde)
        .order_by(limpos.c.id)
        .limit(limite)
    )
    for coluna, valor in (
        (limpos.c.tipo, tipo),
        (limpos.c.fonte, fonte),
        (limpos.c.entidade, entidade),
    ):
        if valor:
            q = q.where(coluna == valor)
    if (escopo := _escopo(cliente)) is not None:
        q = q.where(escopo)
    itens = [_limpo(linha) for linha in (await conn.execute(q)).all()]
    return {"itens": itens, "proximo": itens[-1]["id"] if itens else desde}


async def nota_entidade(
    conn: AsyncConnection, entidade: str, *, cliente: str | None
) -> dict[str, Any]:
    """Tudo o que se sabe de uma entidade, por fonte e tipo: a última versão limpa de cada chave."""
    ultimas = (
        select(limpos.c.chave, func.max(limpos.c.versao).label("versao"))
        .where(limpos.c.entidade == entidade)
        .group_by(limpos.c.chave)
        .subquery()
    )
    q = (
        select(*_COLS_LIMPO)
        .join(ultimas, and_(ultimas.c.chave == limpos.c.chave, ultimas.c.versao == limpos.c.versao))
        .join(brutos, brutos.c.id == limpos.c.bruto_id)
        .order_by(limpos.c.tipo, limpos.c.fonte)
    )
    if (escopo := _escopo(cliente)) is not None:
        q = q.where(escopo)
    registros = [_limpo(linha) for linha in (await conn.execute(q)).all()]
    nota: dict[str, Any] = {
        "entidade": entidade,
        "fontes": sorted({r["fonte"] for r in registros}),
        "tipos": sorted({r["tipo"] for r in registros}),
        "registros": registros,
    }
    if cliente is None:
        pendentes = (
            await conn.execute(
                select(brutos.c.chave, func.count())
                .where(brutos.c.entidade == entidade, brutos.c.estado.in_(estados.PENDENTES))
                .group_by(brutos.c.chave)
            )
        ).all()
        nota["pendentes"] = {chave: n for chave, n in pendentes}
    return nota


async def versoes(
    conn: AsyncConnection, chave: str, *, cliente: str | None
) -> list[dict[str, Any]]:
    q = (
        select(*_COLS_LIMPO)
        .join(brutos, brutos.c.id == limpos.c.bruto_id)
        .where(limpos.c.chave == chave)
        .order_by(limpos.c.versao.desc())
    )
    if (escopo := _escopo(cliente)) is not None:
        q = q.where(escopo)
    return [_limpo(linha) for linha in (await conn.execute(q)).all()]


async def bruto(conn: AsyncConnection, bruto_id: int, com_conteudo: bool) -> dict[str, Any] | None:
    linha = (await conn.execute(select(brutos).where(brutos.c.id == bruto_id))).first()
    if linha is None:
        return None
    item = dict(linha._mapping)
    if com_conteudo:
        item["conteudo"] = (
            await carregar_corpo(conn, linha.hash_bruto)
            if linha.corpo_descartado_em is None
            else None
        )
    return item


async def listar_grupos(conn: AsyncConnection, estado: str | None) -> list[dict[str, Any]]:
    pendentes = (
        select(brutos.c.grupo_id, func.count().label("itens"), func.min(brutos.c.id).label("ex"))
        .where(brutos.c.estado.in_(estados.PENDENTES))
        .group_by(brutos.c.grupo_id)
        .subquery()
    )
    q = (
        select(grupos, func.coalesce(pendentes.c.itens, 0).label("itens"), pendentes.c.ex)
        .outerjoin(pendentes, pendentes.c.grupo_id == grupos.c.id)
        .order_by(grupos.c.primeiro_visto)
    )
    if estado:
        q = q.where(grupos.c.estado == estado)
    saida = []
    agora = time.time()
    for linha in (await conn.execute(q)).all():
        g = dict(linha._mapping)
        exemplo_id = g.pop("ex")
        g["idade_seconds"] = round(agora - g["primeiro_visto"], 1)
        g["exemplo"] = None
        if exemplo_id is not None:
            ex = (
                await conn.execute(
                    select(brutos.c.id, brutos.c.chave, brutos.c.trecho, brutos.c.erro).where(
                        brutos.c.id == exemplo_id
                    )
                )
            ).first()
            if ex is not None:
                g["exemplo"] = dict(ex._mapping)
        saida.append(g)
    return saida


def _percentil(valores: list[float], p: float) -> float | None:
    if not valores:
        return None
    ordenados = sorted(valores)
    indice = min(len(ordenados) - 1, max(0, round(p * (len(ordenados) - 1))))
    return round(ordenados[indice], 1)


def _plural(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


async def resumo(conn: AsyncConnection, janela_seconds: int) -> dict[str, Any]:
    agora = time.time()
    desde = agora - janela_seconds

    async def contar(*condicoes: Any) -> int:
        return int((await conn.execute(select(func.count()).where(*condicoes))).scalar_one())

    recebidos = await contar(brutos.c.recebido_em >= desde)
    na_janela = brutos.c.recebido_em >= desde
    processados = await contar(
        na_janela, brutos.c.estado.not_in((estados.RECEBIDO, estados.CLASSIFICANDO))
    )
    automaticos = await contar(na_janela, brutos.c.primeira_passagem == 1)
    tratados = await contar(brutos.c.processado_em >= desde, brutos.c.estado.in_(estados.TRATADOS))
    sem_mudanca = await contar(
        brutos.c.processado_em >= desde, brutos.c.estado == estados.SEM_MUDANCA
    )
    publicados = int(
        (
            await conn.execute(select(func.count()).where(limpos.c.publicado_em >= desde))
        ).scalar_one()
    )
    na_fila = await contar(brutos.c.estado.in_((estados.RECEBIDO, estados.CLASSIFICANDO)))
    parados = await contar(brutos.c.estado.in_(estados.PENDENTES))

    abertos = (
        await conn.execute(
            select(grupos.c.id, grupos.c.primeiro_visto).where(
                grupos.c.estado == estados.GRUPO_ABERTO
            )
        )
    ).all()
    novos_formatos = sum(1 for g in abertos if g.primeiro_visto >= desde)
    resolvidos = (
        await conn.execute(
            select(grupos.c.primeiro_visto, grupos.c.resolvido_em).where(
                grupos.c.resolvido_em >= desde
            )
        )
    ).all()
    duracoes = [g.resolvido_em - g.primeiro_visto for g in resolvidos]
    pct = round(100 * automaticos / processados, 1) if processados else None

    texto = f"{_plural(tratados, 'tratado', 'tratados')}"
    if pct is not None:
        texto += f" ({pct:g}% sem intervenção)"
    if abertos:
        texto += (
            f", {_plural(len(abertos), 'formato pendente', 'formatos pendentes')}"
            f" com {_plural(parados, 'item parado', 'itens parados')}"
        )
        if novos_formatos:
            texto += f" ({_plural(novos_formatos, 'novo', 'novos')})"
    else:
        texto += ", nenhum item parado"
    if na_fila:
        texto += f"; {na_fila} na fila"

    return {
        "janela_seconds": janela_seconds,
        "texto": texto,
        "recebidos": recebidos,
        "tratados": tratados,
        "publicados": publicados,
        "sem_mudanca": sem_mudanca,
        "na_fila": na_fila,
        "itens_parados": parados,
        "grupos_abertos": len(abertos),
        "formatos_novos": novos_formatos,
        "pendencia_mais_antiga_seconds": (
            round(agora - min(g.primeiro_visto for g in abertos), 1) if abertos else None
        ),
        "percentual_sem_intervencao": pct,
        "resolucao_formato_seconds": {
            "resolvidos": len(duracoes),
            "p50": _percentil(duracoes, 0.5),
            "p95": _percentil(duracoes, 0.95),
        },
    }
