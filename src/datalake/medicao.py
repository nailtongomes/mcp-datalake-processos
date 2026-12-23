"""Comparação de regras de indicador, no processo filho do executor (D-125).

Uma expressão ruim pode levar minutos num texto longo. Aqui ela roda fora do processo da API, com
tempo contado: estourou, o filho é morto e a proposta é recusada.
"""

from __future__ import annotations

import re
import time
from dataclasses import replace
from typing import Any

from .biblioteca import trocar_regras
from .consolidacao import indicadores_de, sem_acento

_MOSTRAR = ("valor", "data", "evidencia", "lista", "montante", "alvo")


def _achado(listas: dict[str, Any], cfg: Any, indicador: str, numeros: set[str]) -> Any:
    achado = indicadores_de(listas, cfg, numeros).get(indicador)
    return {k: achado[k] for k in _MOSTRAR if achado.get(k) is not None} if achado else None


def comparar(
    pacote: dict[str, Any],
    em_uso: dict[str, dict[str, Any]],
    nova: dict[str, Any],
    indicador: str,
    fichas: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Para cada ficha ``(entidade, listas)``, o que o indicador diz hoje e o que passaria a
    dizer."""
    # Só as regras dele: as dos outros não mudam e gastariam o tempo.
    atual = trocar_regras(pacote, em_uso)
    futura = trocar_regras(pacote, {**em_uso, indicador: nova})
    saida: list[dict[str, Any]] = []
    gasto = pior = 0.0
    for entidade, listas in fichas:
        numeros = {re.sub(r"\D", "", entidade)}
        antes = _achado(listas, _so(atual, indicador), indicador, numeros)
        inicio = time.perf_counter()
        depois = _achado(listas, _so(futura, indicador), indicador, numeros)
        durou = time.perf_counter() - inicio
        gasto += durou
        pior = max(pior, durou)
        saida.append({"entidade": entidade, "antes": antes, "depois": depois})
    return {"status": "ok", "itens": saida, "segundos": gasto, "pior": pior}


def contrastar(
    pacote: dict[str, Any],
    em_uso: dict[str, dict[str, Any]],
    indicador: str,
    valor: Any,
    padroes: list[str],
    fichas: list[tuple[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Para cada expressão, em quantas fichas ela aparece onde o indicador já tem outro valor
    (``contra``) e em quantas no total (``vezes``) (D-169)."""
    cfg = _so(trocar_regras(pacote, em_uso), indicador)
    compilados = [re.compile(p) for p in padroes]
    contra, vezes = [0] * len(padroes), [0] * len(padroes)
    for entidade, listas in fichas:
        achado = _achado(listas, cfg, indicador, {re.sub(r"\D", "", entidade)})
        outro = achado is not None and achado["valor"] != valor
        formas = [
            sem_acento(str(i[campo]))
            for lista, (campo, _) in cfg.listas.items()
            for i in listas.get(lista, [])
            if i.get(campo)
        ]
        for n, p in enumerate(compilados):
            if any(p.search(f) for f in formas):
                vezes[n] += 1
                contra[n] += outro
    return {"status": "ok", "contra": contra, "vezes": vezes}


def _so(cfg: Any, indicador: str) -> Any:
    return replace(cfg, regras=tuple(r for r in cfg.regras if r.indicador == indicador))
