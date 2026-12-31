"""O ritmo e o teto do dia de cada coletor, e se ele está parado (D-348).

A API privada cobra por consulta, e o token dela vence em minutos. Quem roda o coletor é outra
máquina, às vezes mais de uma: a conta do dia fica aqui, para o teto valer para todas.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import pausas
from .db import inserir
from .pausas import hoje
from .schema import cotas


async def situacao(conn: AsyncConnection, agora: float | None = None) -> dict[str, dict[str, Any]]:
    """Por coletor que tem algo a dizer: ``parada`` (motivo e até quando) e ``cota`` de hoje."""
    agora = time.time() if agora is None else agora
    saida: dict[str, dict[str, Any]] = {}
    for p in await pausas.atuais(conn, agora):
        if p["sistema"].startswith(pausas.COLETOR):
            parada = {k: p[k] for k in ("motivo", "detalhe", "desde", "ate")}
            saida[p["sistema"].removeprefix(pausas.COLETOR)] = {"parada": parada}
    for r in (await conn.execute(select(cotas))).mappings():
        feitas = r["consultas"] if r["dia"] == hoje(agora) else 0
        cota = {"por_minuto": r["por_minuto"], "por_dia": r["por_dia"], "feitas": feitas}
        cota["restam"] = None if r["por_dia"] is None else max(0, r["por_dia"] - feitas)
        saida.setdefault(r["coletor"], {})["cota"] = cota
    return saida


async def definir(
    conn: AsyncConnection, coletor: str, por_minuto: int | None, por_dia: int | None
) -> None:
    """Vazio: sem limite. O que já foi feito hoje continua contado."""
    limites = {"por_minuto": por_minuto, "por_dia": por_dia}
    await conn.execute(
        inserir(conn, cotas)
        .values(coletor=coletor, consultas=0, **limites)
        .on_conflict_do_update(index_elements=["coletor"], set_=limites)
    )


async def reservar(conn: AsyncConnection, coletor: str, quantas: int) -> int:
    """Conta antes de consultar. Devolve ``quantas``, ou 0 se não cabem no teto de hoje."""
    r = (await conn.execute(select(cotas).where(cotas.c.coletor == coletor))).first()
    if r is None or r.por_dia is None:
        return quantas
    dia = hoje()
    feitas = r.consultas if r.dia == dia else 0
    if feitas + quantas > r.por_dia:
        return 0
    nova = {"dia": dia, "consultas": feitas + quantas}
    await conn.execute(update(cotas).where(cotas.c.coletor == coletor).values(**nova))
    return quantas


def em_palavras(s: dict[str, Any] | None) -> str | None:
    """Por que não consultar agora. ``None``: pode."""
    s = s or {}
    if p := s.get("parada"):
        if p["motivo"] == pausas.LOGIN_VENCIDO:
            return "o token venceu: renove a credencial na máquina que consulta"
        return "a fonte não responde" + (
            f": tentar de novo {pausas.quando(p['ate'])}" if p["ate"] else ""
        )
    if (c := s.get("cota")) and c["restam"] == 0:
        return f"o teto de hoje acabou ({c['por_dia']} consultas): volta amanhã"
    return None
