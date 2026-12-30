"""Texto sem acento, para as regras e as comparações."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence


class Tabela(dict[int, str]):
    """Tabela para ``str.translate`` que aprende cada caractere na primeira vez que o vê."""

    def __init__(self, forma: Callable[[str], str]) -> None:
        self._forma = forma

    def __missing__(self, codigo: int) -> str:
        self[codigo] = forma = self._forma(chr(codigo))
        return forma


def _sem_marcas(texto: str) -> str:
    return "".join(x for x in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(x))


_NAO_ALNUM = re.compile(r"[^0-9a-z]+")


def _forma_de_regra(c: str) -> str:
    return "".join(" " if x.isspace() else x for x in _sem_marcas(c.casefold()) or " ")


_DE_REGRA = Tabela(_forma_de_regra)
DE_COMPARAR = Tabela(lambda c: _sem_marcas(c).casefold())


def com_posicoes(texto: str) -> tuple[str, Sequence[int]]:
    """Minúsculo e sem acento, mas com a pontuação (``(``, ``-``) que as regras usam; devolve
    também, para cada caractere, a posição no original (para a evidência sair como veio)."""
    saida = texto.translate(_DE_REGRA)
    if len(saida) == len(texto):  # cada caractere dá pelo menos um: iguais, a posição é a mesma
        return saida, range(len(texto))
    return saida, [i for i, c in enumerate(texto) for _ in _DE_REGRA[ord(c)]]


def sem_acento(texto: str) -> str:
    """Minúsculo e sem acento, pontuação preservada (para regex escritas por pessoas)."""
    return com_posicoes(texto)[0]


def so_palavras(texto: str) -> str:
    """Minúsculo, sem acento e sem pontuação: a forma de comparar nomes e textos."""
    return _NAO_ALNUM.sub(" ", texto.translate(DE_COMPARAR)).strip()
