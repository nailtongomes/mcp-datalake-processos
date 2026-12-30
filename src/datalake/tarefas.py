"""O trabalho mais útil de agora, para um agente só (D-178).

A ordem é a de quem espera: pedido de cliente, formato que nenhum parser entende, fonte que passou
a preencher menos, os outros pedidos e, por fim, o texto que uma IA pode ler. Quem pega fica com a
tarefa até ``ate``; quem devolve com motivo tira a tarefa da roda até o curador olhar.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados, pausas
from .agentes_ia import CAPTURAR, FISCALIZAR, LER, PROPOR
from .db import inserir
from .pedidos import ABERTO
from .schema import brutos, grupos, propostas, solicitacoes, tarefas
from .schema import pedidos as fila

PEDIDOS, PARSER, FONTE, LEITURA = "pedidos", "parser", "fonte", "leitura"
FISCAL = "fiscal"
PRECISA = {PEDIDOS: CAPTURAR, PARSER: PROPOR, FONTE: PROPOR, LEITURA: LER, FISCAL: FISCALIZAR}
PRAZO = {PARSER: 2 * 3600, FONTE: 2 * 3600, LEITURA: 3600, FISCAL: 2 * 3600}
DEVOLVIDA = 7 * 86_400  # sem decisão do curador, volta a ser oferecida


@dataclass(frozen=True)
class Candidata:
    tipo: str
    chave: str
    por_que: str
    dados: dict[str, Any] = field(default_factory=dict)


async def ocupadas(conn: AsyncConnection, quem: str, agora: float) -> tuple[set[str], set[str]]:
    """(as de outros e as devolvidas, as minhas)."""
    t = tarefas.c
    fora: set[str] = set()
    minhas: set[str] = set()
    for r in await conn.execute(select(t.chave, t.quem, t.devolvida).where(t.ate > agora)):
        (minhas if r.quem == quem and not r.devolvida else fora).add(r.chave)
    return fora, minhas


async def pegar(
    conn: AsyncConnection, chaves: list[str], tipo: str, quem: str, agora: float
) -> float:
    ate = agora + PRAZO[tipo]
    await conn.execute(delete(tarefas).where(tarefas.c.ate <= agora))
    for chave in chaves:
        dados = {"quem": quem, "ate": ate, "devolvida": 0, "motivo": None}
        await conn.execute(
            inserir(conn, tarefas)
            .values(chave=chave, criada_em=agora, **dados)
            .on_conflict_do_update(index_elements=["chave"], set_=dados)
        )
    return ate


async def devolver(
    conn: AsyncConnection, chave: str, quem: str, motivo: str, agora: float | None = None
) -> bool:
    """Só quem está com a tarefa devolve. Fica fora da roda até o curador olhar."""
    agora = time.time() if agora is None else agora
    t = tarefas.c
    r = await conn.execute(
        tarefas.update()
        .where(t.chave == chave, t.quem == quem, t.devolvida == 0, t.ate > agora)
        .values(devolvida=1, motivo=motivo[:1000], ate=agora + DEVOLVIDA)
    )
    return r.rowcount == 1


async def concluir(conn: AsyncConnection, chave: str, quem: str, agora: float) -> bool:
    """Terminou: sai da lista. Só quem está com ela."""
    t = tarefas.c
    r = await conn.execute(
        delete(tarefas).where(t.chave == chave, t.quem == quem, t.devolvida == 0, t.ate > agora)
    )
    return r.rowcount == 1


async def reabrir(conn: AsyncConnection, chaves: list[str]) -> int:
    r = await conn.execute(
        delete(tarefas).where(tarefas.c.chave.in_(chaves), tarefas.c.devolvida == 1)
    )
    return r.rowcount


async def devolvidas(conn: AsyncConnection, agora: float) -> list[dict[str, Any]]:
    t = tarefas.c
    q = select(t.chave, t.quem, t.motivo).where(
        t.devolvida == 1,
        t.ate > agora,
        t.chave.not_like(f"{FISCAL}:%"),  # outro processo serve: não há o que decidir
    )
    return [dict(r) for r in (await conn.execute(q.order_by(t.criada_em))).mappings()]


# --- O que há para fazer --------------------------------------------------------------------


async def de_pedidos(
    conn: AsyncConnection, atende: Callable[..., bool], agora: float
) -> tuple[list[Candidata], list[Candidata]]:
    """Um bloco por sistema: (os que têm cliente esperando, os outros). Fonte pausada fica fora."""
    f = fila.c
    paradas = {p["sistema"] for p in await pausas.atuais(conn, agora)}
    de_cliente = (
        select(solicitacoes.c.pedido_id)
        .where(solicitacoes.c.pedido_id == f.id, solicitacoes.c.cliente.is_not(None))
        .correlate(fila)
        .exists()
    )
    linhas = await conn.execute(
        select(
            f.sistema,
            func.count().label("n"),
            func.count().filter(de_cliente).label("clientes"),
            func.max(f.prioridade).label("prioridade"),
        )
        .where(f.estado == ABERTO, f.sistema.is_not(None))
        .group_by(f.sistema)
    )
    com: list[Candidata] = []
    sem: list[Candidata] = []
    for r in sorted(linhas, key=lambda r: (-r.clientes, -r.prioridade, -r.n, r.sistema)):
        if r.sistema in paradas or not atende(r.sistema):
            continue
        por_que = f"{r.n} pedido(s) na fila de {r.sistema}"
        if r.clientes:
            por_que += f", {r.clientes} de cliente"
        c = Candidata(PEDIDOS, f"pedidos:{r.sistema}", por_que, {"sistema": r.sistema})
        (com if r.clientes else sem).append(c)
    return com, sem


async def de_parser(conn: AsyncConnection, atende: Callable[..., bool]) -> list[Candidata]:
    """Formatos com captura parada, do mais volumoso ao menor. O que já tem proposta esperando
    o curador não é trabalho para mais ninguém."""
    b, g, p = brutos.c, grupos.c, propostas.c
    esperando = (
        select(p.id)
        .where(
            p.grupo_id == g.id,
            p.estado == "avaliada",
            or_(
                func.json_extract(p.avaliacao, "$.aprovavel") == 1,
                func.json_extract(p.avaliacao, "$.so_perda") == 1,
            ),
        )
        .correlate(grupos)
        .exists()
    )
    linhas = await conn.execute(
        select(g.id, g.fonte, g.motor, g.tipo, g.motivo, func.count().label("n"))
        .join(brutos, b.grupo_id == g.id)
        .where(b.estado.in_(estados.PENDENTES), b.corpo_descartado_em.is_(None), ~esperando)
        .group_by(g.id)
        .order_by(func.count().desc(), g.id)
    )
    return [
        Candidata(
            PARSER,
            f"grupo:{r.id}",
            f"{r.n} captura(s) de {r.fonte} ({r.tipo}) que nenhum parser entende: {r.motivo}",
            {"grupo_id": r.id},
        )
        for r in linhas
        if atende(r.fonte, r.motor)
    ]


def de_fonte(piorando: list[dict[str, Any]], atende: Callable[..., bool]) -> list[Candidata]:
    saida = []
    for i in piorando:
        nomes = [
            p.partition("@")[0]
            for t in i["tipos"]
            if any(c.get("caiu") for c in t["campos"])
            for p in t["parsers"]
        ]
        if atende(i["fonte"]) and nomes:
            por_que = f"{i['fonte']} caiu de {i['antes']} para {i['nota']}: " + "; ".join(
                i["por_que"][:3]
            )
            dados = {"fonte": i["fonte"], "parsers": list(dict.fromkeys(nomes))}
            saida.append(Candidata(FONTE, f"fonte:{i['fonte']}", por_que, dados))
    return saida
