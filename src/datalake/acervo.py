"""O acervo de uma OAB, CPF, CNPJ ou nome: a lista inteira a cada busca, e o que mudou (D-362).

Só números: não pede capa nem documento. A situação é a que a busca disse, com o que a comprova; o
que a fonte não disse fica como não informado (D-363).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .conhecimento import retirados_de
from .db import inserir
from .schema import acervo, entidades, etiquetas

ATIVO, ENCERRADO = "ativo", "encerrado"
# Lista deste tamanho pode ter sido cortada no caminho: ninguém "sumiu" por causa dela.
MAX_ACHADOS = 5_000
DITO = {ATIVO: "ativo", ENCERRADO: "encerrado", None: "não informado"}
MUDANCAS = {
    "entrou": "apareceram",
    "encerrou": "encerraram",
    "reabriu": "voltaram a tramitar",
    "sumiu": "sumiram da busca",
}
COLUNAS = {
    "numero": "Processo",
    "situacao": "Situação",
    "mudou": "O que mudou",
    "ultimo_movimento": "Último movimento",
    "tribunal": "Tribunal",
    "classe": "Classe",
    "orgao_julgador": "Órgão julgador",
    "base": "De onde saiu a situação",
}
_BLOCO = 500


async def registrar(
    conn: AsyncConnection,
    vigia: int,
    onde: str,
    numeros: list[str],
    situacoes: Mapping[str, Mapping[str, Any]],
    *,
    agora: float,
    primeira: bool,
    cortada: bool,
) -> None:
    """Uma busca completa: o que entrou, o que mudou de situação e o que sumiu. ``primeira``: é o
    ponto de partida, e nada nela é novidade."""
    a = acervo.c
    daqui = (a.vigia == vigia, a.onde == onde)
    antes = {r.numero: r for r in await conn.execute(select(acervo).where(*daqui))}
    primeira = primeira and not antes
    fora = await retirados_de(conn, numeros)
    linhas = []
    for n in numeros:
        if n in fora:
            continue
        dita, era = situacoes.get(n) or {}, antes.get(n)
        nova = dita.get("situacao")
        if era is None or era.saiu_em is not None:
            entrou = None if primeira else agora
        else:
            entrou = era.entrou_em
        # A busca que desta vez não disse a situação não apaga a que se sabia.
        guarda = nova is None and era is not None
        mudou = era.mudou_em if era else None
        if era and nova and era.situacao and nova != era.situacao:
            mudou = agora
        linhas.append(
            {
                "vigia": vigia,
                "onde": onde,
                "numero": n,
                "situacao": era.situacao if guarda and era else nova,
                "base": era.base if guarda and era else dita.get("base"),
                "ultimo_movimento": dita.get("ultimo_movimento")
                or (era.ultimo_movimento if era else None),
                "entrou_em": entrou,
                "mudou_em": mudou,
                "saiu_em": None,
            }
        )
    vieram = {x["numero"] for x in linhas}
    if not cortada:
        linhas += [
            {**r._mapping, "saiu_em": agora}
            for n, r in antes.items()
            if n not in vieram and n not in fora and r.saiu_em is None
        ]
    if linhas:
        novo = inserir(conn, acervo)
        muda = {
            k: novo.excluded[k]
            for k in ("situacao", "base", "ultimo_movimento", "entrou_em", "mudou_em", "saiu_em")
        }
        await conn.execute(
            novo.on_conflict_do_update(index_elements=["vigia", "onde", "numero"], set_=muda),
            linhas,
        )


async def esquecer(conn: AsyncConnection, vigia: int) -> None:
    await conn.execute(delete(acervo).where(acervo.c.vigia == vigia))


def _juntar(linhas: list[Any], recente: Callable[[Any, float | None], bool]) -> dict[str, Any]:
    """O mesmo processo em mais de um lugar. Tramitando em um, está ativo; só sumiu se sumiu de
    todos."""
    aqui = [r for r in linhas if r["saiu_em"] is None]
    por_situacao = {r["situacao"]: r for r in reversed(aqui or linhas)}
    vale = next(por_situacao[s] for s in (ATIVO, ENCERRADO, None) if s in por_situacao)
    mudou = None
    if not aqui:
        mudou = "sumiu"
    elif all(recente(r, r["entrou_em"]) for r in aqui):
        mudou = "entrou"
    elif vale["situacao"] and recente(vale, vale["mudou_em"]):
        mudou = "encerrou" if vale["situacao"] == ENCERRADO else "reabriu"
    datas = [r["ultimo_movimento"] for r in linhas if r["ultimo_movimento"]]
    return {
        "numero": vale["numero"],
        "situacao": vale["situacao"],
        "base": vale["base"],
        "ultimo_movimento": max(datas, default=None),
        "mudou": mudou,
        "onde": ", ".join(sorted(r["onde"] for r in aqui or linhas)),
    }


async def ver(
    conn: AsyncConnection, v: Mapping[str, Any], desde: float | None = None
) -> dict[str, Any]:
    """O acervo de hoje. ``desde``: o que mudou a partir daí; sem isso, na última busca de cada
    lugar. Quem sumiu aparece só enquanto é novidade."""
    feitas = {onde: b["em"] for onde, b in v["buscas"].items() if b.get("em")}

    def recente(r: Any, quando: float | None) -> bool:
        if quando is None:
            return False
        return quando >= (feitas.get(r["onde"], float("inf")) if desde is None else desde)

    por_numero: dict[str, list[Any]] = {}
    q = select(acervo).where(acervo.c.vigia == v["id"]).order_by(acervo.c.numero, acervo.c.onde)
    for r in (await conn.execute(q)).mappings():
        por_numero.setdefault(r["numero"], []).append(r)
    itens = []
    for linhas in por_numero.values():
        aqui = any(r["saiu_em"] is None for r in linhas)
        if aqui or recente(ultima := max(linhas, key=lambda r: r["saiu_em"]), ultima["saiu_em"]):
            itens.append(_juntar(linhas, recente))
    fichas = await _fichas(conn, v["etiqueta"], [i["numero"] for i in itens])
    vazia = dict.fromkeys(("tribunal", "classe", "orgao_julgador"))
    itens = [i | fichas.get(i["numero"], vazia) for i in itens]
    presentes = [i for i in itens if i["mudou"] != "sumiu"]
    quantos = Counter(i["situacao"] for i in presentes)
    mudancas = Counter(i["mudou"] for i in itens if i["mudou"])
    return {
        "vigia": v["id"],
        "valor": v["valor"],
        "etiqueta": v["etiqueta"],
        "ultima_em": max(feitas.values(), default=None),
        "total": len(presentes),
        "ativos": quantos[ATIVO],
        "encerrados": quantos[ENCERRADO],
        "nao_informados": quantos[None],
        "mudancas": {k: mudancas[k] for k in MUDANCAS},
        "itens": itens,
    }


async def _fichas(
    conn: AsyncConnection, etiqueta: str, numeros: list[str]
) -> dict[str, dict[str, Any]]:
    """O que a ficha já sabe, só dos que estão na carteira desta vigia."""
    saida: dict[str, dict[str, Any]] = {}
    for i in range(0, len(numeros), _BLOCO):
        q = (
            select(entidades.c.entidade, entidades.c.resumo)
            .join(etiquetas, etiquetas.c.entidade == entidades.c.entidade)
            .where(
                etiquetas.c.etiqueta == etiqueta,
                entidades.c.entidade.in_(numeros[i : i + _BLOCO]),
            )
        )
        for nome, resumo in await conn.execute(q):
            campos = (resumo or {}).get("campos") or {}
            saida[nome] = {k: campos.get(k) for k in ("tribunal", "classe", "orgao_julgador")}
    return saida


def para_planilha(d: dict[str, Any]) -> list[dict[str, Any]]:
    """Os ativos primeiro, depois os não informados, os encerrados e os que sumiram."""
    ordem = {ATIVO: 0, None: 1, ENCERRADO: 2}
    itens = sorted(d["itens"], key=lambda i: (i["mudou"] == "sumiu", ordem[i["situacao"]]))
    return [i | {"situacao": DITO[i["situacao"]]} for i in itens]


def em_texto(d: dict[str, Any], limite: int = 60) -> str:
    if d["ultima_em"] is None:
        return f"Acervo de {d['valor']}: ainda sem busca."
    linhas = [
        f"Acervo de {d['valor']} (vigia {d['vigia']}): {d['total']} processo(s), "
        f"{d['ativos']} ativo(s), {d['encerrados']} encerrado(s), "
        f"{d['nao_informados']} sem situação informada pela fonte."
    ]
    mudou = [f"{n} {MUDANCAS[k]}" for k, n in d["mudancas"].items() if n]
    linhas.append(f"O que mudou: {', '.join(mudou) or 'nada'}.")
    novidades = [i for i in d["itens"] if i["mudou"]]
    linhas += [f"- {i['numero']}: {i['mudou']}" for i in novidades[:limite]]
    if len(novidades) > limite:
        linhas.append(f"E mais {len(novidades) - limite}.")
    linhas.append(f"Lista inteira, em planilha: GET /v1/vigias/{d['vigia']}/acervo?formato=csv")
    return "\n".join(linhas)
