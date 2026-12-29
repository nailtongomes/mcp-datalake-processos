"""O que está em uso na base e para onde ela cresce (D-301, D-302)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .agentes_ia import hoje
from .db import Database, inserir
from .schema import entidades, leituras, tamanhos
from .uso import INTERVALO_SECONDS, desde

log = logging.getLogger(__name__)

JANELA = 90  # dias: o ritmo de agora, e não o de um ano atrás
MINIMO = 7  # dias de medida antes de prever
LOTE = 500  # fichas por gravação
AVISAR, URGENTE = 90, 15  # dias até o disco encher


class Leituras:
    """As fichas abertas hoje. Uma gravação por ficha e por dia, juntas, uma vez por minuto."""

    def __init__(self) -> None:
        self._dia = ""
        self._gravadas: set[str] = set()
        self._novas: set[str] = set()

    def abriu(self, nomes: Iterable[str]) -> None:
        if (dia := hoje()) != self._dia:
            self._dia = dia
            self._gravadas.clear()
        self._novas.update(n for n in nomes if n not in self._gravadas)

    async def gravar(self, db: Database) -> int:
        levadas, dia = sorted(self._novas), self._dia
        for i in range(0, len(levadas), LOTE):
            lote = levadas[i : i + LOTE]
            async with db.escrita(fundo=True) as conn:
                novo = inserir(conn, leituras)
                await conn.execute(
                    novo.on_conflict_do_update(
                        index_elements=["entidade"], set_={"dia": novo.excluded.dia}
                    ),
                    [{"entidade": n, "dia": dia} for n in lote],
                )
            self._novas.difference_update(lote)
            if dia == self._dia:
                self._gravadas.update(lote)
        return len(levadas)

    async def laco(self, db: Database, parar: asyncio.Event) -> None:
        while not parar.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(parar.wait(), INTERVALO_SECONDS)
            try:
                await self.gravar(db)
            except Exception:
                log.exception("falha ao gravar as leituras")


async def em_uso(conn: AsyncConnection) -> dict[str, Any]:
    """Quantas fichas alguém abriu há pouco. ``desde``: antes disso ninguém contava."""
    dia = leituras.c.dia
    q = select(func.count().filter(dia >= desde(30)), func.count().filter(dia >= desde(180)))
    d30, d180 = (await conn.execute(q.select_from(leituras))).one()
    inicio = await conn.scalar(select(func.min(tamanhos.c.dia)))
    return {"abertas_30d": d30, "abertas_180d": d180, "desde": inicio}


async def medir(db: Database) -> dict[str, int]:
    """O tamanho de hoje, com a base auxiliar. Roda com a manutenção do dia; fica a última."""
    async with db.leitura() as conn:
        paginas, livres, tamanho = [
            (await conn.exec_driver_sql(f"PRAGMA {p}")).scalar_one()
            for p in ("page_count", "freelist_count", "page_size")
        ]
        processos = await conn.scalar(select(func.count()).select_from(entidades)) or 0
    banco = (paginas - livres) * tamanho + int(db.auxiliar.situacao()["bytes"])
    linha = {"banco": banco, "processos": processos}
    async with db.escrita(fundo=True) as conn:
        novo = inserir(conn, tamanhos).values(dia=hoje(), **linha)
        await conn.execute(novo.on_conflict_do_update(index_elements=["dia"], set_=linha))
    return linha


async def historico(conn: AsyncConnection) -> list[tuple[str, int, int]]:
    t = tamanhos.c
    q = select(t.dia, t.banco, t.processos).where(t.dia >= desde(JANELA)).order_by(t.dia)
    return [(r.dia, r.banco, r.processos) for r in await conn.execute(q)]


def prever(
    medidas: Sequence[tuple[str, int, int]], livres: int | None, copia: int, copias: int
) -> dict[str, Any]:
    """``copia``: bytes da última cópia de segurança, e ``copias``, quantas ficam no mesmo disco:
    elas crescem junto."""
    if not medidas:
        return {}
    (inicio, antes, tinha), (fim, agora, tem) = medidas[0], medidas[-1]
    dias = (date.fromisoformat(fim) - date.fromisoformat(inicio)).days
    saida: dict[str, Any] = {"em_uso_bytes": agora, "medindo_ha_dias": dias}
    if dias < MINIMO:
        return saida
    por_dia = (agora - antes) / dias
    saida |= {
        "por_mes_bytes": round(por_dia * 30),
        "processos_por_mes": round((tem - tinha) / dias * 30),
    }
    if por_dia > 0 and livres is not None:
        por_dia *= 1 + copias * copia / max(agora, 1)
        saida["dias_ate_encher"] = round(livres / por_dia)
    return saida
