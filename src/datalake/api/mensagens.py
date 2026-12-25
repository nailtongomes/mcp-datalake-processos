"""Erros de validação em português e curtos, para quem lê por MCP."""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Mapping
from typing import Any

_FRASES = {
    "missing": "é obrigatório",
    "greater_than_equal": "use {ge} ou mais",
    "greater_than": "use mais que {gt}",
    "less_than_equal": "use no máximo {le}",
    "less_than": "use menos que {lt}",
    "literal_error": "use um destes: {expected}",
    "int_parsing": "precisa ser um número inteiro",
    "int_type": "precisa ser um número inteiro",
    "int_from_float": "precisa ser um número inteiro",
    "float_parsing": "precisa ser um número",
    "float_type": "precisa ser um número",
    "bool_parsing": "use true ou false",
    "bool_type": "use true ou false",
    "string_type": "precisa ser um texto",
    "string_too_short": "precisa de pelo menos {min_length} caractere(s)",
    "string_too_long": "passa de {max_length} caracteres",
    "string_pattern_mismatch": "está fora do formato aceito",
    "list_type": "precisa ser uma lista",
    "dict_type": "precisa ser um objeto",
    "too_short": "precisa de pelo menos {min_length} item(ns)",
    "too_long": "passa de {max_length} itens",
    "extra_forbidden": "não existe neste pedido",
}


def curtos(erros: Iterable[Mapping[str, Any]], maximo: int = 4) -> str:
    """``limite: use 1 ou mais; polo: use um destes: 'ativo' ou 'passivo'``.

    Um campo que aceita vários tipos gera um erro por tipo: fica só o primeiro de cada campo."""
    linhas: dict[str, str] = {}
    for e in erros:
        local = [str(p) for p in e.get("loc", ()) if p not in ("body", "query", "path")]
        # "campos.function-after[...]" e nomes de tipo não dizem nada a quem chamou.
        campo = ".".join(p for p in local if p.replace("_", "").isalnum()) or "pedido"
        if any(campo == c or campo.startswith(f"{c}.") for c in linhas):
            continue
        frase = _FRASES.get(str(e.get("type")))
        try:
            texto = frase.format(**(e.get("ctx") or {})) if frase else ""
        except (KeyError, IndexError):
            texto = ""
        linhas[campo] = texto or str(e.get("msg", "inválido")).removeprefix("Value error, ")
    itens = [f"{c}: {m}" for c, m in linhas.items()]
    resto = f"; e mais {len(itens) - maximo}" if len(itens) > maximo else ""
    return "; ".join(itens[:maximo]) + resto


# Como outros sistemas chamam a mesma coisa. Vale o primeiro que a ferramenta tiver.
_SINONIMOS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("numero", "cnj", "processo", "numero_processo", "numeros", "cnjs", "processos"),
        ("numeros", "numero", "entidade", "q"),
    ),
    (
        ("cpf", "cnpj", "cpf_cnpj", "oab", "documento", "pessoa"),
        ("documento_ou_oab", "documento", "pessoa", "alvo"),
    ),
    (
        ("nome", "query", "busca", "termo", "texto", "parte", "search"),
        ("q", "nome_completo", "alvo"),
    ),
    (("limit", "max", "top", "quantidade"), ("limite",)),
    (
        ("cursor", "offset", "pagina", "page", "proximo", "antes_de", "inicio", "desde"),
        ("depois_de",),
    ),
    (("data", "data_inicio", "inicio", "since"), ("desde", "desde_data", "distribuido_desde")),
    (("peca", "tipo", "pedido"), ("pecas",)),
)


def parecido(recebido: str, aceitos: list[str]) -> str | None:
    """O nome que quem chamou provavelmente queria."""
    texto = recebido.strip().lower()
    for nomes, alvos in _SINONIMOS:
        if texto in nomes and (alvo := next((a for a in alvos if a in aceitos), None)):
            return alvo
    perto = difflib.get_close_matches(texto, aceitos, n=1, cutoff=0.6)
    return perto[0] if perto else None
