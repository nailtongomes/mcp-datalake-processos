"""Comparação de regras de indicador, no processo filho do executor (D-125).

Uma expressão ruim pode levar minutos num texto longo. Aqui ela roda fora do processo da API, com
tempo contado: estourou, o filho é morto e a proposta é recusada.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from typing import Any

from .acentos import sem_acento
from .biblioteca import trocar_regras
from .consolidacao import indicadores_de, normalizar

_MOSTRAR = ("valor", "data", "evidencia", "lista", "montante", "alvo")


def _achado(listas: dict[str, Any], cfg: Any, indicador: str, numeros: set[str]) -> Any:
    achado = indicadores_de(listas, cfg, numeros).get(indicador)
    return {k: achado[k] for k in _MOSTRAR if achado.get(k) is not None} if achado else None


def _abrir(listas: dict[str, Any]) -> dict[str, Any]:
    """As listas da ficha. Vêm em JSON para o processo da API não gastar tempo abrindo."""
    return {k: json.loads(v) if isinstance(v, str) else v for k, v in listas.items()}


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
    for entidade, guardadas in fichas:
        listas = _abrir(guardadas)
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


FORMA = 90  # caracteres que dizem se dois andamentos são o mesmo
_NUMERO = re.compile(r"\d[\d./:-]*")


def sem_regra(
    pacote: dict[str, Any],
    em_uso: dict[str, dict[str, Any]],
    marcos: list[re.Pattern[str]],
    lista: str,
    campo: str,
    fichas: list[str],
) -> dict[str, Any]:
    """Os textos que nenhum marco nem indicador reconhece, juntos pela forma: número não conta, e
    o fim de texto longo também não. ``fichas``: a lista de cada uma, em JSON (D-289)."""
    cfg = trocar_regras(pacote, em_uso)
    formas: dict[str, str | None] = {}  # o texto -> a forma, ou nada se alguma regra o entende
    saida: dict[str, dict[str, Any]] = {}
    total = sem = 0
    for guardada in fichas:
        vistos: set[str] = set()
        for item in json.loads(guardada):
            texto = item.get(campo)
            if not isinstance(texto, str) or not texto.strip():
                continue
            total += 1
            if texto not in formas:
                limpo = sem_acento(texto)
                entende = (
                    (cfg.ruido is not None and cfg.ruido.search(limpo))
                    or any(p.search(normalizar(texto)) for p in marcos)
                    or indicadores_de({lista: [{campo: texto}]}, cfg, set())
                )
                forma = " ".join(_NUMERO.sub("#", limpo).split())[:FORMA]
                formas[texto] = None if entende else forma
            if (achada := formas[texto]) is None:
                continue
            sem += 1
            grupo = saida.setdefault(achada, {"exemplo": texto[:300], "processos": 0, "vezes": 0})
            grupo["vezes"] += 1
            grupo["processos"] += achada not in vistos
            vistos.add(achada)
    return {"status": "ok", "total": total, "sem_regra": sem, "formas": saida}


def _so(cfg: Any, indicador: str) -> Any:
    """As regras do indicador e as dos que servem de prova para ele (D-314)."""
    c = cfg.conclui.get(indicador)
    servem = {indicador, *(n for n, _ in (c.de if c else ()))}
    return replace(
        cfg,
        regras=tuple(r for r in cfg.regras if r.indicador in servem),
        conclui={indicador: c} if c else {},
    )
