"""Quem está atendendo cada fonte agora, para o cliente não ler "na fila" quando nenhum robô passa
por ela (D-181).

Cada pedido de trabalho deixa um rastro: o robô que consulta a fila de um sistema, mesmo vazia, e o
agente que pergunta a próxima tarefa. Entregar também conta. Uma linha por fonte, com a última vez.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .db import inserir
from .schema import atendimentos

PRESENTE = 2 * 3600  # quem passa de hora em hora está atendendo
RASTRO = 60  # robô pergunta a cada segundo; gravar uma vez por minuto basta


async def marcar(
    conn: AsyncConnection,
    fontes: Iterable[str],
    quem: str,
    tribunais: Iterable[str] = (),
    agora: float | None = None,
) -> None:
    """``fontes``: o sistema, ou os padrões do acesso do agente (``tjrn-*``; ``*``: todas)."""
    agora = time.time() if agora is None else agora
    t = atendimentos.c
    onde = sorted(set(tribunais))
    for fonte in dict.fromkeys(fontes):
        q = inserir(conn, atendimentos).values(
            fonte=fonte, visto_em=agora, quem=quem[:80], tribunais=onde
        )
        novo: dict[str, Any] = {"visto_em": agora, "quem": quem[:80]}
        mudou: Any = t.visto_em < agora - RASTRO
        if onde:  # quem só entregou não diz que tribunais atende
            novo["tribunais"] = q.excluded.tribunais
            mudou = or_(mudou, t.tribunais != q.excluded.tribunais)
        await conn.execute(
            q.on_conflict_do_update(index_elements=["fonte"], set_=novo, where=mudou)
        )


@dataclass(frozen=True)
class Presenca:
    """A última passagem de alguém por fonte."""

    linhas: list[tuple[str, float, frozenset[str]]] = field(default_factory=list)
    agora: float = 0.0

    def visto(self, sistema: str | None, tribunal: str | None = None) -> float | None:
        """Quando alguém passou pela última vez por onde este pedido está."""
        vezes = [
            quando
            for fonte, quando, tribunais in self.linhas
            if (fnmatchcase(sistema, fonte) if sistema else fonte == "*" or tribunal in tribunais)
        ]
        return max(vezes, default=None)

    def atende(self, sistema: str | None, tribunal: str | None = None) -> bool:
        visto = self.visto(sistema, tribunal)
        return visto is not None and visto >= self.agora - PRESENTE


async def ler(conn: AsyncConnection, agora: float | None = None) -> Presenca:
    linhas = await conn.execute(select(atendimentos))
    return Presenca(
        [(r.fonte, r.visto_em, frozenset(r.tribunais or ())) for r in linhas],
        time.time() if agora is None else agora,
    )
