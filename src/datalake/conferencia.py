"""As fontes conferidas entre si: qual delas veio cortada (D-171).

Duas fontes do mesmo processo contam os andamentos nos mesmos minutos, com palavras diferentes. Por
isso a comparação é pelo instante, não pelo texto nem pelo total. Um andamento solto que falta é o
que aquela fonte não mostra; um trecho seguido que falta é página que não foi capturada.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .chaves import FONTE_USUARIO
from .consolidacao import Registro

SEGUIDOS = 5  # instantes seguidos que faltam no meio ou no começo
NO_FIM = 3  # os mais novos fazem mais falta
FOLGA = 86_400  # a captura do mesmo dia pode ter saído antes do andamento

_GRAUS = {"JE": "G1", "TR": "G2"}
_ONDE = {
    "no_comeco": "não traz os mais antigos",
    "no_meio": "pulou um trecho",
    "no_fim": "não traz os mais novos",
}


def _grau(item: dict[str, Any]) -> str | None:
    grau = str(item.get("grau") or "") or None
    return _GRAUS.get(grau, grau) if grau else None


def _por_fonte(registros: list[Registro]) -> dict[str, dict[str, Any]]:
    fontes: dict[str, dict[str, Any]] = {}
    for r in registros:
        if r.tipo != "movimentacao" or r.fonte == FONTE_USUARIO or not isinstance(r.dados, dict):
            continue
        f = fontes.setdefault(r.fonte, {"instantes": {}, "total": 0, "em": 0.0})
        f["em"] = max(f["em"], r.publicado_em or 0.0)
        for m in r.dados.get("movimentos") or []:
            if isinstance(m, dict) and (quando := str(m.get("data_hora") or "")[:16]):
                f["instantes"].setdefault(quando, _grau(m))
                f["total"] += 1
    return {n: f for n, f in fontes.items() if f["instantes"]}


def _trechos(linha: list[str], tem: set[str]) -> list[list[str]]:
    """Os pedaços seguidos da linha do tempo que faltam."""
    saida: list[list[str]] = []
    aberto = False
    for t in linha:
        if t in tem:
            aberto = False
        elif aberto:
            saida[-1].append(t)
        else:
            saida.append([t])
            aberto = True
    return saida


def _comparar(uma: dict[str, Any], outra: dict[str, Any]) -> dict[str, Any] | None:
    """O que ``outra`` tem e ``uma``, capturada depois, deveria ter."""
    tem, dela = set(uma["instantes"]), outra["instantes"]
    # Fonte que só dá o dia, ou com o relógio em outro fuso: compara por dia.
    if any(len(t) < 16 for t in (*tem, *dela)) or len(tem & set(dela)) * 2 < len(tem):
        tem, dela = {t[:10] for t in tem}, {t[:10]: g for t, g in dela.items()}
    graus = set(uma["instantes"].values()) - {None}
    # O recurso está em outro sistema: não é falta de quem só mostra a origem.
    aceitos = {None, *(graus or {"G1"})}
    limite = datetime.fromtimestamp(uma["em"] - FOLGA, UTC).isoformat()[: len(max(tem))]
    linha = sorted({t for t, g in dela.items() if g in aceitos and t <= limite} | tem)
    primeiro, ultimo = min(tem), max(tem)
    achados = []
    for trecho in _trechos(linha, tem):
        onde = (
            "no_fim" if trecho[0] > ultimo else "no_comeco" if trecho[-1] < primeiro else "no_meio"
        )
        if len(trecho) >= (NO_FIM if onde == "no_fim" else SEGUIDOS):
            achados.append((onde, trecho))
    if not achados:
        return None
    # O mais novo primeiro: é o que faz diferença para quem acompanha.
    onde, trecho = achados[-1]
    return {
        "onde": onde,
        "faltam": sum(len(t) for _, t in achados),
        "de": trecho[0][:10],
        "ate": trecho[-1][:10],
    }


def conferir(registros: list[Registro]) -> dict[str, Any] | None:
    """``None`` quando só uma fonte traz andamentos: não há com o que comparar."""
    fontes = _por_fonte(registros)
    if len(fontes) < 2:
        return None
    incompletas = []
    for nome, uma in sorted(fontes.items()):
        piores = [
            {"fonte": nome, **falta, "comparada_com": outro}
            for outro, outra in sorted(fontes.items())
            if outro != nome and (falta := _comparar(uma, outra))
        ]
        if piores:
            incompletas.append(max(piores, key=lambda p: p["faltam"]))
    return {
        "andamentos": {n: f["total"] for n, f in sorted(fontes.items())},
        "incompletas": incompletas,
    }


def em_palavras(i: dict[str, Any]) -> str:
    de, ate = ("/".join(reversed(i[k].split("-"))) for k in ("de", "ate"))
    return (
        f"{i['fonte']} {_ONDE[i['onde']]}: faltam andamentos de {i['faltam']} horários que "
        f"{i['comparada_com']} mostra ({de if de == ate else f'{de} a {ate}'})"
    )
