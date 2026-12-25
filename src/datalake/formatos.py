"""Detecção de formato e assinatura de formato (D-09).

A assinatura agrupa itens "parecidos" na caixa de pendências: dois HTMLs do mesmo sistema, com
dados diferentes, devem cair no mesmo grupo; uma mudança de layout, em outro. É determinística e
barata (um parse por item), e ignora o que muda a cada acesso: texto, ids, números, quantidade de
linhas de uma tabela.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from selectolax.lexbor import LexborHTMLParser as HTMLParser

Formato = Literal["html", "json", "texto"]
FORMATOS: tuple[Formato, ...] = ("html", "json", "texto")

_PARECE_HTML = re.compile(r"<\s*(!doctype|html|head|body|div|table|span|p|tr|td|a|ul|li)\b", re.I)
_TEM_DIGITO = re.compile(r"\d")
_ROTULO = re.compile(r"^\s*([^\W\d][\w ./()-]{1,40}?)\s*:", re.U)
_IGNORAR_TAGS = {"script", "style", "noscript", "meta", "link", "br", "-text", "-comment"}


def detectar(texto: str) -> Formato:
    inicio = texto.lstrip()[:1]
    if inicio in ("{", "["):
        try:
            json.loads(texto)
        except ValueError:
            pass
        else:
            return "json"
    if _PARECE_HTML.search(texto[:4096]):
        return "html"
    return "texto"


def _resumo(partes: set[str]) -> str:
    return hashlib.sha256("\n".join(sorted(partes)).encode()).hexdigest()[:16]


def _classes(valor: str | None) -> str:
    if not valor:
        return ""
    # Classes com dígitos costumam ser geradas (sessão, framework); não descrevem o layout.
    tokens = sorted({t for t in valor.split() if not _TEM_DIGITO.search(t)})
    return ".".join(tokens)


def _assinatura_html(texto: str) -> str:
    arvore = HTMLParser(texto)
    raiz = arvore.body or arvore.root
    partes: set[str] = set()
    if raiz is None:
        return _resumo(partes)
    for no in raiz.traverse(include_text=False):
        tag = no.tag
        if tag in _IGNORAR_TAGS:
            continue
        pai = no.parent
        tag_pai = pai.tag if pai is not None else ""
        partes.add(f"{tag_pai}>{tag}.{_classes(no.attributes.get('class'))}")
    return _resumo(partes)


def _caminhos_json(valor: Any, prefixo: str, saida: set[str]) -> None:
    if isinstance(valor, dict):
        for chave, filho in valor.items():
            caminho = f"{prefixo}.{chave}" if prefixo else str(chave)
            saida.add(caminho)
            _caminhos_json(filho, caminho, saida)
    elif isinstance(valor, list):
        for filho in valor:
            _caminhos_json(filho, f"{prefixo}[]", saida)


def _assinatura_json(texto: str) -> str:
    partes: set[str] = set()
    _caminhos_json(json.loads(texto), "", partes)
    return _resumo(partes)


def _forma_linha(linha: str) -> str:
    forma = re.sub(r"\d+", "9", linha.strip())
    forma = re.sub(r"[^\W\d_]+", "a", forma)
    return forma[:24]


def _assinatura_texto(texto: str) -> str:
    linhas = [linha for linha in texto.splitlines() if linha.strip()][:200]
    rotulos = {m.group(1).strip().lower() for linha in linhas if (m := _ROTULO.match(linha))}
    if len(rotulos) >= 2:
        return _resumo({f"rotulo:{r}" for r in rotulos})
    return _resumo({f"linha:{_forma_linha(linha)}" for linha in linhas[:5]})


def assinatura(texto: str, formato: Formato) -> str:
    try:
        if formato == "html":
            return _assinatura_html(texto)
        if formato == "json":
            return _assinatura_json(texto)
    except (ValueError, RecursionError):
        pass
    return _assinatura_texto(texto)


def trecho(texto: str, formato: Formato, limite: int = 400) -> str:
    """Início legível do conteúdo, espaços colapsados: a referência que fica após a retenção."""
    base = texto
    if formato == "html":
        arvore = HTMLParser(texto)
        for no in arvore.css("script, style"):
            no.decompose()
        raiz = arvore.body or arvore.root
        if raiz is not None:
            base = raiz.text(separator=" ")
    resumo = " ".join(base.split())
    return resumo if len(resumo) <= limite else resumo[: limite - 1] + "…"
