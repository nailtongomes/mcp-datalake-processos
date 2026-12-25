"""Busca dentro dos textos: publicações, andamentos e arquivos com texto (D-158).

O índice (FTS5) tem uma linha por processo e guarda só as palavras; o texto é lido da ficha na
hora de mostrar o trecho. As palavras precisam estar no mesmo texto: "penhora" num andamento e
"salário" noutro não é um achado.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .analises import Filtro
from .conhecimento import registros_atuais
from .consolidacao import normalizar, sem_acento
from .schema import entidades, textos

# onde -> (lista da ficha, campos do texto, campo da data)
ONDE = {
    "publicacoes": ("publicacoes", ("texto",), "data_disponibilizacao"),
    "andamentos": ("movimentos", ("descricao",), "data_hora"),
    "arquivos": ("arquivos", ("nome", "texto"), "data"),
}
COM_TEXTO = ("peticao-inicial", "arquivo")  # tipos que trazem o texto de um arquivo
POR_PROCESSO = 3
LIDOS = 60  # processos abertos por chamada, para achar as palavras no mesmo texto
MARGEM = 140
MAX_PALAVRAS = 12


def _do_arquivo(dados: Any) -> list[dict[str, Any]]:
    if not isinstance(dados, dict):
        return []
    saida = []
    for a in dados.get("arquivos") or []:
        if isinstance(a, dict) and (corpo := a.get("texto") or dados.get("texto")):
            saida.append({"id": a.get("id"), "nome": a.get("nome"), "texto": corpo})
    return saida


def _arquivos(registros: list[Any]) -> list[dict[str, Any]]:
    """O texto mais completo de cada arquivo, como na leitura (D-151)."""
    achados: dict[Any, dict[str, Any]] = {}
    for r in registros:
        if r.tipo in COM_TEXTO:
            for a in _do_arquivo(r.dados):
                if len(a["texto"]) > len(achados.get(a["id"], {}).get("texto", "")):
                    achados[a["id"]] = a
    return list(achados.values())


async def indexar(
    conn: AsyncConnection, entidade: str, consolidado: dict[str, Any] | None, registros: list[Any]
) -> None:
    """Na mesma transação da ficha. Texto igual não regrava o índice."""
    linha = (await conn.execute(select(textos).where(textos.c.entidade == entidade))).first()
    if consolidado is None:
        if linha is not None:
            await conn.execute(text("DELETE FROM textos_fts WHERE rowid = :i"), {"i": linha.id})
            await conn.execute(delete(textos).where(textos.c.id == linha.id))
        return
    listas = {**consolidado.get("listas", {}), "arquivos": _arquivos(registros)}
    colunas = {
        onde: "\n".join(
            str(item[c]) for item in listas.get(lista, []) for c in campos if item.get(c)
        )
        for onde, (lista, campos, _) in ONDE.items()
    }
    sha = hashlib.sha256("\x00".join(colunas.values()).encode()).hexdigest()[:16]
    if linha is not None and linha.sha == sha:
        return
    if linha is not None:
        numero = linha.id
        await conn.execute(text("DELETE FROM textos_fts WHERE rowid = :i"), {"i": numero})
        await conn.execute(update(textos).where(textos.c.id == numero).values(sha=sha))
    else:
        nova = insert(textos).values(entidade=entidade, sha=sha).returning(textos.c.id)
        numero = (await conn.execute(nova)).scalar_one()
    await conn.execute(
        text(
            "INSERT INTO textos_fts(rowid, publicacoes, andamentos, arquivos) "
            "VALUES (:i, :publicacoes, :andamentos, :arquivos)"
        ),
        {"i": numero, **colunas},
    )


def termos(q: str) -> list[str]:
    """``rescisão indireta`` são duas palavras; ``"rescisão indireta"``, uma expressão; ``rescis*``,
    começo de palavra."""
    saida: list[str] = []
    for expressao, solta in re.findall(r'"([^"]+)"|(\S+)', q):
        palavras = re.findall(r"\w+", normalizar(expressao or solta))
        if not palavras:
            continue
        if expressao:
            saida.append(" ".join(palavras))
        else:  # "3000-1" vira duas palavras, como no índice
            saida += palavras[:-1]
            saida.append(palavras[-1] + ("*" if solta.endswith("*") else ""))
    return list(dict.fromkeys(saida))[:MAX_PALAVRAS]


def _expressao(lista: list[str], onde: str | None) -> str:
    partes = [f'"{t[:-1]}"*' if t.endswith("*") else f'"{t}"' for t in lista]
    return (f"{onde} : " if onde else "") + "(" + " AND ".join(partes) + ")"


def _padroes(lista: list[str]) -> list[re.Pattern[str]]:
    return [
        re.compile(r"\b" + r"\W+".join(t.rstrip("*").split()) + ("" if t.endswith("*") else r"\b"))
        for t in lista
    ]


def trecho(corpo: str, padroes: list[re.Pattern[str]]) -> str | None:
    """O pedaço em volta da primeira palavra; ``None`` se faltar alguma no texto."""
    original = " ".join(corpo.split())
    plano = sem_acento(original).lower()
    if len(plano) != len(original):
        original = plano
    achados = [p.search(plano) for p in padroes]
    if not all(achados):
        return None
    # A janela que começa onde cabem mais palavras.
    lugares = sorted(m.start() for m in achados if m)
    centro = max(lugares, key=lambda x: sum(x <= y < x + 2 * MARGEM for y in lugares))
    inicio, fim = max(0, centro - MARGEM), min(len(original), centro + 2 * MARGEM)
    return (
        ("…" if inicio else "") + original[inicio:fim].strip() + ("…" if fim < len(plano) else "")
    )


def procurar(
    listas: dict[str, list[dict[str, Any]]],
    padroes: list[re.Pattern[str]],
    onde: str | None = None,
    desde: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Os textos que têm todas as palavras, dos mais novos para os mais antigos, e quantos são."""
    achados = []
    for nome, (lista, campos, data) in ONDE.items():
        if onde and nome != onde:
            continue
        for item in listas.get(lista, []):
            quando = str(item.get(data) or "")[:10]
            if desde and not quando >= desde:
                continue
            corpo = " — ".join(str(item[c]) for c in campos if item.get(c))
            if pedaco := trecho(corpo, padroes):
                achado = {"onde": nome, "data": quando or None, "trecho": pedaco}
                if nome == "arquivos":
                    achado |= {"arquivo": item.get("id"), "nome": item.get("nome")}
                elif nome == "publicacoes":
                    achado["link"] = item.get("link")
                achados.append(achado)
    achados.sort(key=lambda a: str(a["data"] or ""), reverse=True)
    return achados[:POR_PROCESSO], len(achados)


async def buscar(
    conn: AsyncConnection,
    q: str,
    *,
    cliente: str | None,
    onde: str | None = None,
    etiqueta: str | None = None,
    desde: str | None = None,
    limite: int = 20,
    inicio: int = 0,
) -> dict[str, Any]:
    """Processos em que as palavras aparecem no mesmo texto, do mais recente para o mais antigo.

    ``proximo`` é o ``inicio`` da página seguinte. ``candidatos`` conta os processos que têm as
    palavras em algum lugar; em parte deles elas estão em textos diferentes e eles não aparecem.
    Da segunda página em diante só vem se já estiver na mão: contar custa caro (D-222)."""
    lista = termos(q)
    if not lista:
        raise ValueError("diga ao menos uma palavra para procurar")
    com_palavras = (
        select(textos.c.entidade)
        .where(
            textos.c.id.in_(
                text("SELECT rowid FROM textos_fts WHERE textos_fts MATCH :expressao")
                .bindparams(expressao=_expressao(lista, onde))
                .columns(textos.c.id)
            )
        )
        .scalar_subquery()
    )
    base = Filtro(etiqueta=etiqueta, novidades_desde=None if onde == "arquivos" else desde).aplicar(
        select(entidades.c.entidade).where(entidades.c.entidade.in_(com_palavras)), cliente
    )
    ordem = base.order_by(entidades.c.ultimo_evento.desc().nulls_last(), entidades.c.entidade)
    nomes = list((await conn.execute(ordem.offset(inicio).limit(LIDOS + 1))).scalars())
    total: int | None = inicio + len(nomes)
    if len(nomes) > LIDOS:
        contar = select(func.count()).select_from(base.subquery())
        total = (await conn.execute(contar)).scalar_one() if not inicio else None
    elif not nomes and inicio:
        total = None  # passou do fim: daqui não dá para saber quantos são
    padroes = _padroes(lista)
    itens: list[dict[str, Any]] = []
    lidos = 0
    for nome in nomes[:LIDOS]:
        if len(itens) == limite:
            break
        lidos += 1
        linha = (
            await conn.execute(
                select(entidades.c.consolidado, entidades.c.resumo).where(
                    entidades.c.entidade == nome
                )
            )
        ).first()
        if linha is None:
            continue
        listas = dict(linha.consolidado.get("listas", {}))
        listas["arquivos"] = (
            _arquivos(await registros_atuais(conn, nome))
            if onde in (None, "arquivos") and listas.get("arquivos")
            else []
        )
        achados, quantos = procurar(listas, padroes, onde, desde)
        if not achados:
            continue
        campos = (linha.resumo or {}).get("campos", {})
        itens.append(
            {
                "numero": nome,
                "classe": campos.get("classe"),
                "orgao": campos.get("orgao_julgador"),
                "achados": achados,
                "total": quantos,
            }
        )
    return {
        "q": q,
        "palavras": lista,
        "candidatos": total,
        "itens": itens,
        "proximo": inicio + lidos if lidos < len(nomes) else None,
    }
