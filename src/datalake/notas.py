"""A nota de cada fonte: quanto do que ela manda vira dado, e quanto da ficha ela preenche (D-162).

A fonte que nunca informou um campo não perde ponto por ele: o campo aparece em ``nunca_traz``. O
que já veio e deixou de vir derruba a nota, e é isso que mostra o site que mudou ou o parser que
piorou.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import estados
from .schema import brutos, limpos

DIA = 86_400
AMOSTRA = 100  # leituras por fonte, tipo e período: basta para a taxa e não lê a base toda
MINIMO = 10  # com menos leituras que isto em um dos períodos, não há comparação
QUEDA = 1.0  # pontos de nota
QUEDA_CAMPO = 20  # pontos percentuais: um campo que some não se esconde na média

Regra = Callable[[dict[str, Any]], bool | None]


def _tem(campo: str) -> Regra:
    return lambda d: d.get(campo) not in (None, "", [], {})


def _em_todos(lista: str, *campos: str) -> Regra:
    """Algum dos ``campos`` em cada item. Sem itens, ``None``: quem responde é "tem a lista"."""

    def regra(d: dict[str, Any]) -> bool | None:
        itens = [i for i in d.get(lista) or [] if isinstance(i, dict)]
        return all(any(i.get(c) for c in campos) for i in itens) if itens else None

    return regra


def _documento_das_partes(d: dict[str, Any]) -> bool | None:
    partes = [p for p in d.get("partes") or [] if p.get("polo") in ("ativo", "passivo")]
    return any(p.get("documento") for p in partes) if partes else None


# O que se espera de cada tipo de dado. Tipo que não está aqui (classificação de IA, descoberta)
# não é captura de processo e não recebe nota.
ESPERADO: dict[str, dict[str, Regra]] = {
    "capa": {
        "classe": _tem("classe"),
        "órgão julgador": _tem("orgao_julgador"),
        "data de distribuição": _tem("data_distribuicao"),
        "valor da causa": _tem("valor_causa"),
        "partes": _tem("partes"),
        "CPF ou CNPJ de parte": _documento_das_partes,
    },
    "movimentacao": {
        "andamentos": _tem("movimentos"),
        "data dos andamentos": _em_todos("movimentos", "data_hora"),
        "descrição dos andamentos": _em_todos("movimentos", "descricao"),
    },
    "publicacao": {
        "publicações": _tem("publicacoes"),
        "data das publicações": _em_todos("publicacoes", "data_disponibilizacao"),
        "texto das publicações": _em_todos("publicacoes", "texto"),
        "intimados ou advogados": _em_todos("publicacoes", "destinatarios", "advogados"),
    },
    "documentos": {
        "documentos": _tem("documentos"),
        "data dos documentos": _em_todos("documentos", "data_juntada"),
        "tipo dos documentos": _em_todos("documentos", "tipo", "nome"),
    },
    "arquivo": {
        "arquivos": _tem("arquivos"),
        "link ou texto": _em_todos("arquivos", "local", "texto"),
    },
    "peticao-inicial": {
        "texto": _tem("texto"),
        "valor da causa": _tem("valor_causa"),
        "OAB de advogado": _tem("oabs"),
    },
}


Leitura = tuple[str, dict[str, bool | None]]  # o parser e o que veio de cada campo


def _taxas(leituras: list[Leitura], tipo: str) -> dict[str, float]:
    saida = {}
    for campo in ESPERADO[tipo]:
        respostas = [r for _, veio in leituras if (r := veio[campo]) is not None]
        if respostas:
            saida[campo] = 100 * sum(respostas) / len(respostas)
    return saida


def _media(valores: list[float]) -> float | None:
    return sum(valores) / len(valores) if valores else None


def _tipo(tipo: str, agora: list[Leitura], antes: list[Leitura]) -> dict[str, Any]:
    atual, velho = _taxas(agora, tipo), _taxas(antes, tipo)
    contam = [c for c in ESPERADO[tipo] if atual.get(c) or velho.get(c)]
    comparar = min(len(agora), len(antes)) >= MINIMO
    campos = []
    for c in contam:
        linha: dict[str, Any] = {"campo": c, "pct": round(atual.get(c, 0))}
        if comparar and c in velho:
            linha["antes"] = round(velho[c])
            if velho[c] - atual.get(c, 0) >= QUEDA_CAMPO:
                linha["caiu"] = True
        campos.append(linha)
    versoes = {parser for parser, _ in agora}
    novas = sorted(versoes - {parser for parser, _ in antes}) if comparar else []
    return {
        "tipo": tipo,
        "leituras": len(agora),
        "campos": campos,
        "nunca_traz": [c for c in ESPERADO[tipo] if c not in contam and c in atual],
        "parsers": sorted(versoes),
        **({"parser_novo": novas} if novas else {}),
        "_atual": _media([atual.get(c, 0) for c in contam]),
        "_antes": _media([velho.get(c, 0) for c in contam]) if comparar else None,
    }


def _nota(aproveitadas: float | None, preenchimento: float | None) -> float | None:
    if preenchimento is None:
        # Nada virou dado: se havia o que ler, a nota é zero.
        return 0.0 if aproveitadas == 0 else None
    return round(10 * (1.0 if aproveitadas is None else aproveitadas) * preenchimento / 100, 1)


def _porques(f: dict[str, Any]) -> list[str]:
    """Em palavras, do que mais derruba a nota ao que menos: é o que se lê primeiro."""
    porque = []
    if f["pendentes"]:
        porque.append(f"{f['pendentes']} de {f['capturas']} capturas nenhum parser entendeu")
    caiu = [
        f"{c['campo']}: {c['pct']}%, eram {c['antes']}%"
        for t in f["tipos"]
        for c in t["campos"]
        if c.get("caiu")
    ]
    novo = [
        p
        for t in f["tipos"]
        if any(c.get("caiu") for c in t["campos"])
        for p in t.get("parser_novo", [])
    ]
    porque += caiu
    if novo:
        porque.append(f"o parser mudou no período: {', '.join(sorted(set(novo)))}")
    baixos = sorted(
        (c["pct"], c["campo"])
        for t in f["tipos"]
        for c in t["campos"]
        if c["pct"] < 80 and not c.get("caiu")
    )
    return porque + [f"{campo}: {pct}%" for pct, campo in baixos[:4]]


async def por_fonte(
    conn: AsyncConnection, dias: int = 30, fonte: str | None = None, agora: float | None = None
) -> dict[str, Any]:
    """Uma nota de 0 a 10 por fonte, nos últimos ``dias``, e a dos ``dias`` anteriores."""
    agora = time.time() if agora is None else agora
    inicio, divisao = agora - 2 * dias * DIA, agora - dias * DIA
    b, limpo = brutos.c, limpos.c
    periodo = case((limpo.publicado_em >= divisao, 1), else_=0)
    ordem = func.row_number().over(
        partition_by=(limpo.fonte, limpo.tipo, periodo), order_by=limpo.id.desc()
    )
    recentes = (
        select(limpo.id, periodo.label("novo"), ordem.label("ordem"))
        .join(brutos, b.id == limpo.bruto_id)
        .where(
            limpo.publicado_em >= inicio,
            limpo.publicado_em <= agora,
            limpo.tipo.in_(ESPERADO),
            b.historico == 0,
            *([limpo.fonte == fonte] if fonte else []),
        )
        .subquery()
    )
    lidos: dict[str, dict[str, tuple[list[Leitura], list[Leitura]]]] = defaultdict(dict)
    consulta = (
        select(
            limpo.fonte,
            limpo.tipo,
            limpo.script,
            limpo.script_versao,
            limpo.dados,
            recentes.c.novo,
        )
        .join(recentes, recentes.c.id == limpo.id)
        .where(recentes.c.ordem <= AMOSTRA)
    )
    async for r in await conn.stream(consulta):
        # Segredo de justiça não informa quase nada, e não é culpa da fonte.
        if isinstance(r.dados, dict) and not r.dados.get("segredo_justica"):
            veio = {campo: regra(r.dados) for campo, regra in ESPERADO[r.tipo].items()}
            periodos = lidos[r.fonte].setdefault(r.tipo, ([], []))
            periodos[r.novo].append((f"{r.script}@{r.script_versao}", veio))

    recebidas = select(
        b.fonte,
        case((b.recebido_em >= divisao, 1), else_=0).label("novo"),
        func.count().label("total"),
        func.count().filter(b.estado.in_(estados.PENDENTES)).label("pendentes"),
    ).where(
        b.recebido_em >= inicio,
        b.recebido_em <= agora,
        b.historico == 0,
        *([b.fonte == fonte] if fonte else []),
    )
    volumes: dict[str, dict[int, tuple[int, int]]] = defaultdict(dict)
    for v in await conn.execute(recebidas.group_by(b.fonte, "novo")):
        volumes[v.fonte][v.novo] = (v.total, v.pendentes)

    itens = []
    for nome in sorted(lidos.keys() | volumes.keys()):
        total, pendentes = volumes[nome].get(1, (0, 0))
        antes_total, antes_pendentes = volumes[nome].get(0, (0, 0))
        tipos = [_tipo(t, novo, velho) for t, (velho, novo) in sorted(lidos[nome].items()) if novo]
        nota = _nota(
            1 - pendentes / total if total else None,
            _media([t["_atual"] for t in tipos if t["_atual"] is not None]),
        )
        if nota is None:
            continue
        velhos = [t["_antes"] for t in tipos if t["_antes"] is not None]
        antes = (
            _nota(1 - antes_pendentes / antes_total if antes_total else None, _media(velhos))
            if velhos
            else None
        )
        for t in tipos:
            del t["_atual"], t["_antes"]
        item = {
            "fonte": nome,
            "nota": nota,
            "antes": antes,
            "piorou": antes is not None
            and (antes - nota >= QUEDA or any(c.get("caiu") for t in tipos for c in t["campos"])),
            "capturas": total,
            "pendentes": pendentes,
            "tipos": tipos,
        }
        itens.append({**item, "por_que": _porques(item)})
    itens.sort(key=lambda i: (not i["piorou"], i["nota"], i["fonte"]))
    return {
        "dias": dias,
        "consultado_em": agora,
        "piorou": sum(i["piorou"] for i in itens),
        "itens": itens,
    }
