"""Receitas: como fazer as tarefas comuns, servidas pela API e pelo MCP (D-62).

O texto fica em ``receitas.md`` ao lado deste arquivo (vai na imagem com o código). Cada receita
é uma seção ``## `caso` — Título``; o índice e a busca por caso saem desses cabeçalhos.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

_ARQUIVO = Path(__file__).with_name("receitas.md")
_CABECALHO = re.compile(r"^## `([a-z0-9-]+)` — (.+)$", re.M)


@cache
def texto() -> str:
    return _ARQUIVO.read_text(encoding="utf-8")


@cache
def _secoes() -> dict[str, tuple[str, str]]:
    conteudo = texto()
    achados = list(_CABECALHO.finditer(conteudo))
    secoes = {}
    for i, m in enumerate(achados):
        fim = achados[i + 1].start() if i + 1 < len(achados) else len(conteudo)
        secoes[m.group(1)] = (m.group(2).strip(), conteudo[m.start() : fim].rstrip() + "\n")
    return secoes


def indice() -> list[dict[str, str]]:
    return [{"caso": caso, "titulo": titulo} for caso, (titulo, _) in _secoes().items()]


def receita(caso: str) -> str | None:
    achado = _secoes().get(caso.strip().lower())
    return achado[1] if achado else None
