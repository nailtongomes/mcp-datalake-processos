"""Que parser serve a cada sistema de tribunal (D-262).

O sistema sai do nome do parser (``eproc_captura_html``): assim o que é aprovado hoje aparece hoje,
sem versão nova do serviço. O que falta sai dos sistemas que os tribunais usam (pacote.json).
"""

from __future__ import annotations

import ast
import time
import unicodedata
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .biblioteca import Biblioteca
from .pipeline import NaoEncontrado
from .schema import brutos

NOMES = {
    "pje": "PJe",
    "eproc": "eproc",
    "jusbr": "Jus.br (PDPJ)",
    "djen": "DJEN",
    "datajud": "DataJud",
    "esaj": "e-SAJ",
    "projudi": "Projudi",
    "portal": "portal próprio",
}
APELIDOS = {"pdpj": "jusbr", "cnj": "jusbr", "saj": "esaj", "pjetr": "pje", "comunica": "djen"}
DIAS = 7


def codigo(texto: str) -> str:
    """``Jus.br`` e ``PDPJ`` são ``jusbr``; ``tjrn-1g-pje`` é ``pje``."""
    fim = texto.strip().lower().split("-")[-1] if texto.count("-") >= 2 else texto.lower()
    sem = unicodedata.normalize("NFKD", fim).encode("ascii", "ignore").decode()
    limpo = "".join(c for c in sem if c.isalnum())
    return APELIDOS.get(limpo, limpo)


def _descricao(fonte: str) -> str:
    doc = ast.get_docstring(ast.parse(fonte)) or ""
    return " ".join(doc.split("\n\n")[0].split())


async def leituras(conn: AsyncConnection, dias: float) -> list[dict[str, Any]]:
    """Quanto cada versão de parser leu e quanto falhou."""
    b = brutos.c
    falhas = func.count().filter(b.estado == "falhou")
    q = (
        select(
            b.script,
            b.script_versao,
            func.count().label("total"),
            falhas.label("falhas"),
            func.max(b.processado_em).label("ultima"),
        )
        .where(
            b.script.is_not(None),
            b.processado_em >= time.time() - dias * 86400,
            b.historico == 0,
            b.estado.in_(("limpo", "superado", "sem_mudanca", "falhou")),
        )
        .group_by(b.script, b.script_versao)
        .order_by(falhas.desc(), b.script, b.script_versao)
    )
    return [
        dict(x, sucesso_pct=round(100 * (1 - x["falhas"] / x["total"]), 1))
        for x in (await conn.execute(q)).mappings()
    ]


async def mapa(conn: AsyncConnection, bib: Biblioteca, sistema: str | None) -> dict[str, Any]:
    tribunais: dict[str, set[str]] = {}
    for tribunal, rotas in bib.tribunais.items():
        for r in rotas:
            tribunais.setdefault(codigo(r.sistema), set()).add(tribunal)
    conhecidos = NOMES.keys() | tribunais.keys()
    uso = {(x["script"], x["script_versao"]): x for x in await leituras(conn, DIAS)}
    parsers = []
    for s in sorted(bib.scripts.values(), key=lambda s: s.nome):
        dele = next((c for p in s.nome.split("_") if (c := codigo(p)) in conhecidos), None)
        x = uso.get((s.nome, s.versao), {})
        parsers.append(
            {
                "nome": s.nome,
                "sistema": dele,
                "tipo": s.tipo,
                "versao": s.versao,
                "sha": s.sha,
                "schema_versao": bib.schemas[s.tipo].versao,
                "formatos": s.formatos,
                "prioridade": s.prioridade,
                "descricao": _descricao(s.codigo),
                "leituras": x.get("total", 0),
                "sucesso_pct": x.get("sucesso_pct"),
            }
        )
    com = {p["sistema"] for p in parsers}
    if sistema is not None:
        sistema = codigo(sistema)
        if sistema not in conhecidos:
            raise NaoEncontrado(f"sistema desconhecido: são {', '.join(sorted(conhecidos))}")
        parsers = [p for p in parsers if p["sistema"] == sistema]
    return {
        "dias": DIAS,
        "sistemas": [
            {
                "sistema": c,
                "nome": NOMES.get(c, c),
                "tribunais": len(tribunais.get(c, ())),
                "tem_parser": c in com,
            }
            for c in sorted(conhecidos, key=lambda c: (c not in com, -len(tribunais.get(c, ())), c))
            if sistema in (None, c)
        ],
        "parsers": parsers,
    }
