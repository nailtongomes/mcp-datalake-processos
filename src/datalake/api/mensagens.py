"""Erros de validação em português e curtos, para quem lê por MCP."""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection, Iterable, Mapping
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
    "finite_number": "precisa ser um número",
    "model_attributes_type": "precisa ser um objeto JSON, com Content-Type: application/json",
    "model_type": "precisa ser um objeto",
    "json_invalid": "o corpo não é um JSON válido",
}


def frase(e: Mapping[str, Any]) -> str:
    """O que está errado, em português. ``ctx`` traz os limites; o valor recebido não entra."""
    modelo = _FRASES.get(str(e.get("type")), "")
    ctx = {k: str(v).replace(" or ", " ou ") for k, v in (e.get("ctx") or {}).items()}
    try:
        return modelo.format(**ctx) or str(e.get("msg", "inválido")).removeprefix("Value error, ")
    except (KeyError, IndexError):
        return "valor inválido"


# O que os softwares tentam por costume, e onde a coisa está.
_ONDE_FICA = (
    (
        "/v1/processo",
        "Para ler um processo, GET /v1/entidades/{numero}; para buscar, "
        "GET /v1/entidades?q=…; vários de uma vez, POST /v1/processos.",
    ),
    ("/v1/busca", "Para buscar processos, GET /v1/entidades?q=…"),
    ("/v1/search", "Para buscar processos, GET /v1/entidades?q=…"),
    ("/v1/consulta", "Para buscar processos, GET /v1/entidades?q=…"),
)


def sem_rota(metodo: str, caminho: str, rotas: Iterable[tuple[str, Collection[str]]]) -> str:
    """Endereço que não existe, ou que não aceita o método: diz qual é o certo."""
    aceitos = {r: set(m) - {"HEAD", "OPTIONS"} for r, m in _por_caminho(rotas).items()}
    limpo = re.sub(r"^(?:/v1)+(?=/|$)", "/v1", re.sub(r"//+", "/", caminho)).rstrip("/")
    certa = next((r for r in aceitos if _casa(r, limpo)), None)
    dica = next((d for prefixo, d in _ONDE_FICA if limpo.startswith(prefixo)), "")
    if certa and metodo in aceitos[certa]:
        return f"este endereço não existe: use {metodo} {certa}"
    if certa:
        return f"{certa} aceita {', '.join(sorted(aceitos[certa]))}, e não {metodo}. {dica}".strip()
    if not dica:
        perto = difflib.get_close_matches(limpo, list(aceitos), n=1, cutoff=0.75)
        dica = f"O mais parecido é {perto[0]}." if perto else "Os que existem estão em /docs."
    return f"este endereço não existe. {dica}"


def _por_caminho(rotas: Iterable[tuple[str, Collection[str]]]) -> dict[str, set[str]]:
    saida: dict[str, set[str]] = {}
    for caminho, metodos in rotas:
        saida.setdefault(re.sub(r":path\}", "}", caminho), set()).update(metodos)
    return saida


def _casa(rota: str, caminho: str) -> bool:
    partes = (re.escape(p) if not p.startswith("{") else r"[^/]+" for p in rota.split("/"))
    return re.fullmatch("/".join(partes), caminho) is not None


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
        linhas[campo] = frase(e)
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
