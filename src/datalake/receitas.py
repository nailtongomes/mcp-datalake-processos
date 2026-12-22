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


# O que serve a um cliente (D-107): o resto cita rotas que o token dele não alcança.
CLIENTE = ("cliente", "carteira", "solicitar", "formato", "novidades", "problema")


def do_cliente() -> str:
    return "# Guia do cliente\n\n" + "\n".join(_secoes()[caso][1] for caso in CLIENTE)


def indice(cliente: bool = False) -> list[dict[str, str]]:
    return [
        {"caso": caso, "titulo": titulo}
        for caso, (titulo, _) in _secoes().items()
        if not cliente or caso in CLIENTE
    ]


def receita(caso: str, cliente: bool = False) -> str | None:
    nome = caso.strip().lower()
    achado = _secoes().get(nome)
    return achado[1] if achado and (not cliente or nome in CLIENTE) else None
