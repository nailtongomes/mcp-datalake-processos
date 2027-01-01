"""Receitas: como fazer as tarefas comuns, servidas pela API e pelo MCP (D-62).

O texto fica em ``receitas.md`` ao lado deste arquivo (vai na imagem com o código). Cada receita
é uma seção ``## `caso` — Título``; o índice e a busca por caso saem desses cabeçalhos.

Quem não sabe o nome escreve o que quer fazer (D-352): a busca por palavras olha as receitas e os
guias de ``docs/`` que servem a quem pergunta. Um trecho de guia se pede como ``guia.titulo``.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from functools import cache
from pathlib import Path

from .acentos import sem_acento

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
CLIENTE = (
    "cliente",
    "carteira",
    "solicitar",
    "formato",
    "formato-padrao",
    "novidades",
    "problema",
)


def do_cliente() -> str:
    return "# Guia do cliente\n\n" + "\n".join(_secoes()[caso][1] for caso in CLIENTE)


def indice(cliente: bool = False) -> list[dict[str, str]]:
    return [
        {"caso": caso, "titulo": titulo}
        for caso, (titulo, _) in _secoes().items()
        if not cliente or caso in CLIENTE
    ]


def receita(caso: str, cliente: bool = False, equipe: bool = False) -> str | None:
    nome = caso.strip().lower()
    achado = _acervo(cliente, equipe).get(nome)
    return achado[1] if achado else None


# --- Busca por palavras (D-352) -----------------------------------------------------------------

# Na imagem, o Dockerfile copia os guias para dentro do pacote; no repositório, eles estão em docs/.
GUIAS_DO_CLIENTE = ("cliente",)
GUIAS_DA_EQUIPE = ("cliente", "duvidas", "curador")
_PASTAS = (Path(__file__).with_name("guias"), Path(__file__).parents[2] / "docs")
# Pergunta é o negrito que abre um parágrafo; no meio do texto, é só destaque.
_TITULO = re.compile(
    r"^#{2,3} (?P<secao>.+)|(?<=\n\n)(?:<a id=[^>]+></a>)?\*\*(?P<pergunta>.+?)\*\*", re.M
)
_LINK_LOCAL = re.compile(r"\[([^\]]+)\]\((?!https?:)[^)]*\)")
_ANCORA = re.compile(r"<a id=[^>]+></a>")
_COMUNS = frozenset(
    re.findall(
        r"\w+",
        "a ao aos as com como da das de do dos e ela ele em entre essa esse esta este eu faco "
        "fazer isso ja mais meu meus minha minhas na nao nas no nos o os ou para pela pelo por "
        "posso qual quais quando que quero se sem ser seu sobre sua tem ter um uma voce",
    )
)
_RAIZ = 6  # letras: "acompanhar" acha "acompanhamento"
_NO_TITULO, _REPETE = 4, 3


def _palavras(frase: str) -> list[str]:
    achadas = re.findall(r"[a-z0-9]{2,}", sem_acento(frase).lower())
    return [w[:_RAIZ] for w in achadas if w not in _COMUNS]


@cache
def _guia(nome: str) -> dict[str, tuple[str, str]]:
    """Os trechos de um guia: cada seção e, nas dúvidas, cada pergunta. Guia que não veio na
    instalação fica de fora da busca, e as receitas continuam."""
    arquivo = next((p for pasta in _PASTAS if (p := pasta / f"{nome}.md").is_file()), None)
    if arquivo is None:
        return {}
    conteudo = _LINK_LOCAL.sub(r"\1", arquivo.read_text(encoding="utf-8"))
    achados = [m for m in _TITULO.finditer(conteudo) if m["secao"] or nome == "duvidas"]
    trechos = {}
    for i, m in enumerate(achados):
        fim = achados[i + 1].start() if i + 1 < len(achados) else len(conteudo)
        corpo = _ANCORA.sub("", conteudo[m.start() : fim]).strip()
        if "\n" not in corpo and m["secao"]:  # só o título: o texto está nas perguntas dele
            continue
        titulo = (m["secao"] or m["pergunta"]).strip()
        codigo = "-".join(re.findall(r"[a-z0-9]+", sem_acento(titulo).lower())[:8])
        trechos[f"{nome}.{codigo}"] = (titulo, corpo + "\n")
    return trechos


@cache
def _acervo(cliente: bool, equipe: bool) -> dict[str, tuple[str, str]]:
    """O que quem pergunta pode ler. ``cliente``: só as receitas dele; ``equipe``: todo guia."""
    acervo = {k: v for k, v in _secoes().items() if not cliente or k in CLIENTE}
    for nome in GUIAS_DA_EQUIPE if equipe and not cliente else GUIAS_DO_CLIENTE:
        acervo |= _guia(nome)
    return acervo


@cache
def _contagens(cliente: bool, equipe: bool) -> dict[str, tuple[frozenset[str], Counter[str]]]:
    return {
        caso: (frozenset(_palavras(f"{caso} {titulo}")), Counter(_palavras(corpo)))
        for caso, (titulo, corpo) in _acervo(cliente, equipe).items()
    }


def buscar(
    frase: str, cliente: bool = False, equipe: bool = False, limite: int = 5
) -> list[dict[str, str]]:
    """Do mais perto ao menos. Palavra rara pesa mais, e no título mais ainda."""
    trechos, pedidas = _contagens(cliente, equipe), set(_palavras(frase))
    peso = {
        w: math.log((1 + len(trechos)) / n)
        for w in pedidas
        if (n := sum(w in titulo or w in corpo for titulo, corpo in trechos.values()))
    }
    pontos = {
        caso: sum(
            p * (_NO_TITULO * (w in titulo) + min(corpo[w], _REPETE)) for w, p in peso.items()
        )
        for caso, (titulo, corpo) in trechos.items()
    }
    ordem = sorted((c for c, n in pontos.items() if n), key=lambda c: (-pontos[c], c))
    acervo = _acervo(cliente, equipe)
    return [{"caso": c, "titulo": acervo[c][0]} for c in ordem[:limite]]
