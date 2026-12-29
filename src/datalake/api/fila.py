"""Quem trabalha agora (D-299): poucas chamadas por vez, e a próxima é a de quem importa mais.

O serviço é um processo só. Trinta chamadas juntas de um cliente não terminam antes: elas se
atrapalham, e quem chega depois espera por todas. Aqui cada uma espera a vez de trabalhar. A vez é
do painel, depois dos clientes e por último dos agentes da equipe e de quem está na faixa lenta; no
mesmo grupo, é uma de cada um.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

PAINEL, CLIENTE, FUNDO = 0, 1, 2


class FilaDeTrabalho:
    """A chamada que passa de ``CURTA`` devolve a vez e segue ao lado: consulta pesada, download e
    espera longa não seguram quem só abre uma ficha."""

    JUNTAS = 2
    CURTA = 0.03  # segundos
    VEZES = 4  # a cada tantas seguidas, uma entra do grupo que ficou para trás

    def __init__(self) -> None:
        self._livres = self.JUNTAS
        self._seguidas = 0
        # Grupo -> quem -> as chamadas dele. A ordem do dicionário é a do rodízio.
        self._grupos: tuple[dict[str, deque[asyncio.Future[None]]], ...] = ({}, {}, {})

    def _proxima(self) -> asyncio.Future[None] | None:
        while com_fila := [g for g in self._grupos if g]:
            atrasado = len(com_fila) > 1 and self._seguidas >= self.VEZES
            grupo = com_fila[-1 if atrasado else 0]
            quem = next(iter(grupo))
            dele = grupo.pop(quem)
            chamada = dele.popleft()
            if dele:
                grupo[quem] = dele  # volta para o fim do rodízio
            if chamada.done():  # desistiu enquanto esperava
                continue
            self._seguidas = 0 if atrasado or len(com_fila) == 1 else self._seguidas + 1
            return chamada
        return None

    def _devolver(self) -> None:
        if proxima := self._proxima():
            proxima.set_result(None)
        else:
            self._livres += 1

    @asynccontextmanager
    async def vez(self, grupo: int, quem: str) -> AsyncIterator[None]:
        laco = asyncio.get_running_loop()
        if self._livres:  # com vaga, não há ninguém esperando
            self._livres -= 1
        else:
            chamada = laco.create_future()
            self._grupos[grupo].setdefault(quem, deque()).append(chamada)
            try:
                await chamada
            except asyncio.CancelledError:
                if chamada.done() and not chamada.cancelled():  # a vez já era dela: passa adiante
                    self._devolver()
                raise
        com_a_vez = True

        def largar() -> None:
            nonlocal com_a_vez
            if com_a_vez:
                com_a_vez = False
                self._devolver()

        demorou = laco.call_later(self.CURTA, largar)
        try:
            yield
        finally:
            demorou.cancel()
            largar()
