"""Exemplos para treinar um classificador fora do Datalake (D-312).

O serviço não treina nem roda modelo (D-152): entrega o texto, a resposta e quem respondeu. O valor
está em ``quem``: o que o curador corrigiu e o que o próprio tribunal disse ensinam o que a
expressão regular não sabe; o que só a regra respondeu ensinaria a imitá-la.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

from sqlalchemy import func, select

from . import atos
from .analises import LOTE_ITENS
from .biblioteca import Biblioteca
from .compactado import em_texto
from .consolidacao import indicadores_da_publicacao, indicadores_de, normalizar
from .correcoes import ATO
from .db import Database
from .schema import entidades

CURADOR, TRIBUNAL, IA, REGRA = "curador", "tribunal", "ia", "regra"
PARTE_DE_TESTE = 5  # um processo em cada cinco
DIAS_ATE_PUBLICAR = 20  # do lançamento no andamento até a decisão sair no diário
_DECIDEM = ("sentenca", "acordao", "decisao")


def conjunto(numero: str) -> str:
    """O processo inteiro vai para um lado só, e sempre para o mesmo."""
    n = int(hashlib.sha256(numero.encode()).hexdigest()[:8], 16)
    return "teste" if n % PARTE_DE_TESTE == 0 else "treino"


def _dias(de: Any, ate: Any) -> int | None:
    try:
        return (date.fromisoformat(str(ate)[:10]) - date.fromisoformat(str(de)[:10])).days
    except ValueError:
        return None


def _pelo_andamento(
    bib: Biblioteca, alvo: str, numero: str, ficha: dict[str, Any]
) -> tuple[str, Any] | None:
    """(id da publicação, valor) quando o tribunal lançou o resultado no andamento e uma decisão
    só foi publicada logo depois. Com duas, não dá para saber de qual é."""
    movimentos = ficha.get("movimentos") or []
    achado = indicadores_de({"movimentos": movimentos}, bib.indicadores, {normal(numero)}).get(alvo)
    if not achado or not achado.get("data"):
        return None
    perto = [
        p
        for p in ficha["publicacoes"]
        if (d := _dias(achado["data"], p.get("data_disponibilizacao"))) is not None
        and 0 <= d <= DIAS_ATE_PUBLICAR
        and atos.classificar(p)["tipo"] in _DECIDEM
    ]
    return (perto[0]["id"], achado["valor"]) if len(perto) == 1 else None


def normal(numero: str) -> str:
    return "".join(c for c in numero if c.isdigit())


def do_processo(
    bib: Biblioteca, alvo: str, numero: str, ficha: dict[str, Any]
) -> list[dict[str, Any]]:
    """``ficha``: ``publicacoes``, ``movimentos`` e ``indicadores`` do consolidado."""
    andamento = None if alvo == ATO else _pelo_andamento(bib, alvo, numero, ficha)
    geral = (ficha.get("indicadores") or {}).get(alvo) or {}
    da_ia = normalizar(geral.get("evidencia") or "") if geral.get("origem") == "ia" else ""
    saida = []
    for p in ficha["publicacoes"]:
        texto = str(p.get("texto") or "").strip()
        if not texto:
            continue
        certo = (p.get("corrigido") or {}).get(alvo)
        if alvo == ATO:
            ato = atos.classificar(p)
            quem = {atos.CURADOR: CURADOR, atos.TRIBUNAL: TRIBUNAL}.get(ato["de"], REGRA)
            resposta: Any = ato["tipo"]
        elif certo is not None:
            resposta, quem = certo["valor"], CURADOR
        elif andamento and andamento[0] == p.get("id"):
            resposta, quem = andamento[1], TRIBUNAL
        elif da_ia and da_ia in normalizar(texto):
            resposta, quem = geral["valor"], IA
        else:
            lido = indicadores_da_publicacao(p, bib, numero).get(alvo) or {}
            resposta, quem = lido.get("valor", False), REGRA
        saida.append(
            {
                "texto": texto,
                "resposta": resposta,
                "quem": quem,
                "conjunto": conjunto(numero),
                "numero": numero,
                "publicacao": p.get("id"),
                "data": p.get("data_disponibilizacao"),
            }
        )
    return saida


async def exemplos(
    db: Database,
    bib: Biblioteca,
    alvo: str,
    quem: frozenset[str],
    depois_de: str | None = None,
    limite_entidades: int | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Uma linha por publicação com resposta de quem foi pedido, sem texto repetido."""
    e = entidades.c
    corpo = em_texto(e.consolidado)
    pedaco = func.json_object(
        "publicacoes",
        func.json_extract(corpo, "$.listas.publicacoes"),
        "movimentos",
        func.json_extract(corpo, "$.listas.movimentos") if alvo != ATO else None,
        "indicadores",
        func.json_extract(corpo, "$.indicadores"),
    )
    vistos: set[bytes] = set()
    depois, lidos = depois_de or "", 0
    while limite_entidades is None or lidos < limite_entidades:
        tamanho = min(LOTE_ITENS, (limite_entidades or LOTE_ITENS + lidos) - lidos)
        q = (
            select(e.entidade, pedaco.label("ficha"))
            .where(
                e.entidade > depois,
                func.json_array_length(corpo, "$.listas.publicacoes") > 0,
                func.coalesce(func.json_extract(e.resumo, "$.campos.segredo_justica"), 0) == 0,
            )
            .order_by(e.entidade)
            .limit(tamanho)
        )
        async with db.leitura() as conn:
            lote = (await conn.execute(q)).all()
        for r in lote:
            for linha in do_processo(bib, alvo, r.entidade, json.loads(r.ficha)):
                if linha["quem"] not in quem:
                    continue
                marca = hashlib.sha256(normalizar(linha["texto"]).encode()).digest()[:12]
                if marca not in vistos:
                    vistos.add(marca)
                    yield linha
        lidos += len(lote)
        if len(lote) < tamanho:
            return
        depois = lote[-1].entidade
