"""Vigiar OAB, CPF, CNPJ ou nome (D-136): quem acompanhar, e o que a busca trouxe.

O serviço não busca nada: diz o que está na hora de buscar, com qual coletor e com o comando
pronto, junto do que falta capturar (D-131). Quem roda devolve os números achados; cada processo
ganha a etiqueta da vigia e, se ainda não existia, a ficha mínima (D-56).
"""

from __future__ import annotations

import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import coletores
from .chaves import chave_pessoa
from .db import inserir
from .schema import etiquetas, vigias

DIA = 86_400
POR = ("oab", "cpf", "cnpj", "nome")
# O diário publica com atraso, e uma volta pode falhar no meio: a busca recua um pouco.
RECUO_DIAS = 3
DESDE_PADRAO_DIAS = 30
FOLGA = 2 * 3_600  # rodar às 8h01 num dia e às 8h00 no outro ainda é "todo dia"
# O nome vai para uma linha de comando, entre aspas: nada que o terminal interprete (D-131).
_NOME = re.compile(r"\w[\w .&/,'()+-]{4,119}")


class VigiaInvalida(ValueError):
    pass


def ler_alvo(texto: str) -> tuple[str, str]:
    """``RN1234``, ``cnpj:11.222.333/0001-81`` ou ``FULANO DE TAL`` -> (por, valor)."""
    texto = " ".join(texto.split())
    prefixo, dois_pontos, resto = texto.partition(":")
    prefixo = prefixo.lower() if dois_pontos else ""
    if prefixo != "nome":
        if chave := chave_pessoa(texto):
            por, _, valor = chave.partition(":")
            return por, valor
        if prefixo in POR or not re.search(r"[^\W\d_]{3}", texto):
            raise VigiaInvalida("CPF ou CNPJ com dígito errado, ou OAB sem a UF (ex.: RN1234)")
    nome = resto.strip() if prefixo == "nome" else texto
    if not _NOME.fullmatch(nome):
        raise VigiaInvalida(
            "nome: de 5 a 120 letras, números, espaço e . & / , ' ( ) + - (sem aspas nem $)"
        )
    return "nome", nome


async def definir(
    conn: AsyncConnection,
    *,
    por: str,
    valor: str,
    etiqueta: str,
    dias: int,
    desde: date | None,
    autor: str,
) -> int:
    """Uma vigia por alvo: enviar de novo muda a etiqueta e o prazo, sem esquecer as buscas."""
    mudaveis: dict[str, Any] = {"etiqueta": etiqueta, "dias": dias, "autor": autor}
    if desde is not None:
        mudaveis["desde"] = desde.isoformat()
        mudaveis["buscas"] = {}  # voltar no tempo é buscar tudo de novo
    inicio = desde or datetime.now(UTC).date() - timedelta(days=DESDE_PADRAO_DIAS)
    codigo = await conn.scalar(
        inserir(conn, vigias)
        .values(
            alvo=f"{por}:{valor.casefold()}",
            por=por,
            valor=valor,
            criado_em=time.time(),
            **{"desde": inicio.isoformat(), "buscas": {}, **mudaveis},
        )
        .on_conflict_do_update(index_elements=["alvo"], set_=mudaveis)
        .returning(vigias.c.id)
    )
    assert codigo is not None
    return int(codigo)


async def remover(conn: AsyncConnection, codigo: int) -> str | None:
    alvo: str | None = await conn.scalar(
        delete(vigias).where(vigias.c.id == codigo).returning(vigias.c.alvo)
    )
    return alvo


def _ultima(v: Any) -> float | None:
    return max((b["em"] for b in v["buscas"].values()), default=None)


def _servem(v: Any, disponiveis: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in disponiveis if (c["buscas"] or {}).get(v["por"])]


def atrasada(v: Any, agora: float) -> bool:
    """Passou de dois prazos sem busca: alguém deixou de rodar."""
    referencia = _ultima(v) or v["criado_em"]
    return bool(agora - referencia > (2 * v["dias"]) * DIA + FOLGA)


async def listar(conn: AsyncConnection, agora: float | None = None) -> list[dict[str, Any]]:
    agora = time.time() if agora is None else agora
    disponiveis = await coletores.listar(conn, rascunhos=False)
    saida = []
    for r in (await conn.execute(select(vigias).order_by(vigias.c.id))).mappings():
        v = {k: x for k, x in r.items() if k not in ("autor", "alvo")}
        v["ultima_em"] = _ultima(r)
        v["atrasada"] = atrasada(r, agora)
        v["coletores"] = [c["nome"] for c in _servem(r, disponiveis)]
        saida.append(v)
    return saida


def _comando(modelo: str, v: Any, desde: str) -> str:
    valor = f'"{v["valor"]}"' if v["por"] == "nome" else v["valor"]
    return (
        modelo.replace("{desde}", desde)
        .replace("{vigia}", str(v["id"]))
        .replace("{etiqueta}", v["etiqueta"])
        .replace("{valor}", valor)
    )


async def a_buscar(conn: AsyncConnection, agora: float | None = None) -> dict[str, Any]:
    """As buscas que venceram, uma por coletor que sabe fazê-la, e as que ninguém sabe."""
    agora = time.time() if agora is None else agora
    linhas = (await conn.execute(select(vigias).order_by(vigias.c.id))).mappings().all()
    if not linhas:
        return {"buscas": [], "buscas_sem_coletor": []}
    disponiveis = await coletores.listar(conn, rascunhos=False)
    buscas, sem = [], []
    for v in linhas:
        servem = _servem(v, disponiveis)
        if not servem:
            sem.append({k: v[k] for k in ("id", "por", "valor", "etiqueta")})
        for c in servem:
            feita = (v["buscas"].get(c["nome"]) or {}).get("em")
            if feita is not None and agora - feita < v["dias"] * DIA - FOLGA:
                continue
            desde = v["desde"]
            if feita is not None:
                recuo = datetime.fromtimestamp(feita, UTC).date() - timedelta(days=RECUO_DIAS)
                desde = recuo.isoformat()
            buscas.append(
                {
                    **{k: v[k] for k in ("id", "por", "valor", "etiqueta")},
                    "desde": desde,
                    "coletor": coletores.para_rodar(c),
                    "comando": _comando(c["buscas"][v["por"]], v, desde),
                }
            )
    return {"buscas": buscas, "buscas_sem_coletor": sem}


async def obter(conn: AsyncConnection, codigo: int) -> dict[str, Any] | None:
    r = (await conn.execute(select(vigias).where(vigias.c.id == codigo))).mappings().first()
    return dict(r) if r else None


async def sem_a_etiqueta(conn: AsyncConnection, etiqueta: str, numeros: list[str]) -> list[str]:
    """Os que ainda não tinham a etiqueta: o que é novo para quem vigia."""
    tem: set[str] = set()
    for i in range(0, len(numeros), 500):
        tem.update(
            await conn.scalars(
                select(etiquetas.c.entidade).where(
                    etiquetas.c.etiqueta == etiqueta,
                    etiquetas.c.entidade.in_(numeros[i : i + 500]),
                )
            )
        )
    return [n for n in numeros if n not in tem]


async def registrar_busca(
    conn: AsyncConnection, codigo: int, coletor: str, achados: int, novos: int
) -> None:
    v = await obter(conn, codigo)
    if v is None:  # removida enquanto a busca rodava
        return
    buscas = {**v["buscas"], coletor: {"em": time.time(), "achados": achados, "novos": novos}}
    await conn.execute(update(vigias).where(vigias.c.id == codigo).values(buscas=buscas))
