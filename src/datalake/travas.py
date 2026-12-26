"""Trava de quem tira a base em lote ou insiste acima do limite (D-247).

A conta é por cliente, somando todos os acessos dele, e fica na memória: reiniciar o serviço a
recomeça. A trava fica no banco e só o curador a tira.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Iterable
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.exc import DBAPIError

from .db import Database
from .schema import auditoria, travas

log = logging.getLogger(__name__)

EXTRACAO, INSISTENCIA = "extracao", "insistencia"
ACOES = ("liberar", "desligar", "ligar")
# Com ou sem pontuação.
NUMERO = re.compile(rb"(?<!\d)\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}(?!\d)")
DIA, HORA = 86_400, 60  # segundos; minutos
INSISTIR = 30  # minutos acima do limite, dentro de uma hora


class Travado(Exception):
    """O que este cliente está baixando passou do limite."""


class Travas:
    def __init__(self, db: Database, por_dia: int) -> None:
        self.db, self.por_dia = db, por_dia
        self._linhas: dict[str, dict[str, Any]] = {}
        self._lidos: dict[str, tuple[float, set[bytes]]] = {}
        self._minutos: dict[str, deque[int]] = {}

    async def carregar(self) -> None:
        async with self.db.leitura() as conn:
            linhas = await conn.execute(select(travas))
        self._linhas = {r.cliente: dict(r._mapping) for r in linhas}

    def listar(self) -> list[dict[str, Any]]:
        return sorted(self._linhas.values(), key=lambda t: (t["desde"] is None, t["cliente"]))

    def travados(self) -> list[dict[str, Any]]:
        return [t for t in self.listar() if t["desde"] is not None]

    def mensagem(self, cliente: str | None) -> str | None:
        """O que dizer a quem está travado; ``None`` para quem não está."""
        t = self._linhas.get(cliente or "")
        if t is None or t["desde"] is None:
            return None
        return (
            f"acesso travado por segurança: este cliente {t['detalhes']}. Se é uso normal, peça a "
            "liberação a quem forneceu o código; repetir a chamada não adianta"
        )

    def _olha(self, cliente: str) -> bool:
        return cliente not in self._linhas  # desligada, ou já travada: nada a contar

    async def leu(self, cliente: str, processos: Iterable[bytes | str]) -> bool:
        """Soma processos diferentes que saíram da base em 24 horas. Devolve se está travado."""
        if self.por_dia and self._olha(cliente):
            agora = time.time()
            desde, vistos = self._lidos.get(cliente, (agora, set()))
            if agora - desde > DIA:
                desde, vistos = agora, set()
            self._lidos[cliente] = desde, vistos
            vistos.update(
                (p.encode() if isinstance(p, str) else p).translate(None, b"-.") for p in processos
            )
            if len(vistos) > self.por_dia:
                await self._travar(
                    cliente,
                    EXTRACAO,
                    f"tirou da base mais de {self.por_dia} processos diferentes em 24 horas",
                )
        return self.mensagem(cliente) is not None

    async def acompanhar(
        self, cliente: str | None, fluxo: AsyncIterator[dict[str, Any]]
    ) -> AsyncIterator[dict[str, Any]]:
        """Um download, contado linha a linha: comprimido ou no formato do cliente, o número do
        processo pode nem aparecer no que sai. ``cliente`` vazio: não conta."""
        async for item in fluxo:
            if cliente and await self.leu(cliente, [item.get("entidade") or str(item)]):
                raise Travado(self.mensagem(cliente))
            yield item

    async def insistiu(self, cliente: str) -> None:
        """Passou do dobro do limite: ignora o 429. Meia hora disso em uma hora não é um pico."""
        if not self._olha(cliente):
            return
        minutos = self._minutos.setdefault(cliente, deque(maxlen=INSISTIR))
        minuto = int(time.time() // 60)
        if minutos and minutos[-1] == minuto:
            return
        minutos.append(minuto)
        if len(minutos) == INSISTIR and minuto - minutos[0] < HORA:
            texto = f"passou do dobro do limite por minuto em {INSISTIR} minutos da última hora"
            await self._travar(cliente, INSISTENCIA, texto)

    async def _travar(self, cliente: str, motivo: str, detalhes: str) -> None:
        linha = {
            "cliente": cliente,
            "desligada": 0,
            "desde": time.time(),
            "motivo": motivo,
            "detalhes": detalhes,
        }
        self._linhas[cliente] = linha  # vale já, mesmo que a gravação demore
        log.warning("cliente travado (%s): %s", motivo, cliente)
        try:
            await self._gravar(cliente, linha, "sistema", "travar_cliente", {"motivo": motivo})
        except DBAPIError as exc:  # disco cheio: a trava vale até o serviço reiniciar
            log.warning("a trava de %s não foi gravada: %s", cliente, exc.orig)

    async def decidir(self, cliente: str, acao: str, quem: str) -> None:
        """``liberar`` tira a trava e recomeça a conta; ``desligar`` também não trava mais este
        cliente; ``ligar`` volta a contar."""
        self._lidos.pop(cliente, None)
        self._minutos.pop(cliente, None)
        vazia = {"cliente": cliente, "desde": None, "motivo": None, "detalhes": None}
        linha = {**vazia, "desligada": 1} if acao == "desligar" else None
        await self._gravar(cliente, linha, quem, f"{acao}_trava", None)
        if linha:
            self._linhas[cliente] = linha
        else:
            self._linhas.pop(cliente, None)

    async def _gravar(
        self, cliente: str, linha: dict[str, Any] | None, quem: str, acao: str, detalhes: Any
    ) -> None:
        async with self.db.escrita() as conn:
            await conn.execute(delete(travas).where(travas.c.cliente == cliente))
            if linha:
                await conn.execute(insert(travas).values(**linha))
            await conn.execute(
                insert(auditoria).values(
                    quando=time.time(), quem=quem, acao=acao, alvo=cliente, detalhes=detalhes
                )
            )
