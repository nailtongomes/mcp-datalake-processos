"""Versões do que o serviço guarda e entrega: coletores e roteiros (D-121, D-127, D-128).

Uma linha por versão. O que o curador salva já vale; o que a IA salva espera a aprovação dele. Uma
versão por nome está em uso, e voltar atrás é apontar para outra, sem copiar nada.
"""

from __future__ import annotations

import difflib
import re
import time
from typing import Any

from sqlalchemy import Table, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .erros import Conflito, NaoEncontrado

NOME = re.compile(r"[a-z][a-z0-9_-]{1,79}")
MANTER = 5  # aprovadas guardadas por nome, para poder voltar


def situacao(linha: Any) -> str:
    return "aprovado" if linha["aprovado_em"] else "rascunho"


async def ultima(conn: AsyncConnection, t: Table, nome: str) -> dict[str, Any] | None:
    q = select(t).where(t.c.nome == nome).order_by(t.c.versao.desc()).limit(1)
    linha = (await conn.execute(q)).mappings().first()
    return dict(linha) if linha else None


async def atual(conn: AsyncConnection, t: Table, nome: str) -> int | None:
    """A versão de onde se deve partir: o rascunho à espera ou, sem ele, a que está em uso."""
    c = t.c
    pendente = await conn.scalar(
        select(func.max(c.versao)).where(
            c.nome == nome,
            c.arquivado == 0,
            c.aprovado_em.is_(None),
            c.versao > _maior_aprovada(t, nome),
        )
    )
    if pendente:
        return int(pendente)
    versao = await conn.scalar(select(c.versao).where(c.nome == nome, c.em_uso == 1))
    return int(versao) if versao else None


def _maior_aprovada(t: Table, nome: str) -> Any:
    return (
        select(func.coalesce(func.max(t.c.versao), 0))
        .where(t.c.nome == nome, t.c.aprovado_em.is_not(None))
        .scalar_subquery()
    )


async def conferir_base(conn: AsyncConnection, t: Table, nome: str, base: int | None) -> str | None:
    """Quem editou a v3 quando já existe a v4 desfaria a v4 sem saber (D-129)."""
    agora = await atual(conn, t, nome)
    if agora is None or (base is not None and base >= agora):
        return None
    if base is None:
        return (
            f"já havia a v{agora}: diga versao_base, a versão de onde você partiu, para o "
            "serviço avisar quando ela estiver velha"
        )
    raise Conflito(
        f"você partiu da v{base}, mas {nome} já está na v{agora}. Nada foi gravado: veja o que "
        f"mudou da v{base} para a v{agora}, refaça a edição sobre ela e mande versao_base={agora}"
    )


async def usar(
    conn: AsyncConnection, t: Table, nome: str, versao: int, quem: str, *, rascunho: bool = False
) -> dict[str, Any]:
    """Põe a versão em uso: aprova o rascunho ou volta a uma já aprovada."""
    c = t.c
    alvo = (await conn.execute(select(t).where(c.nome == nome, c.versao == versao))).mappings()
    linha = alvo.first()
    if linha is None or (rascunho and linha["aprovado_em"]):
        raise NaoEncontrado(
            f"não há rascunho {nome}@{versao} para aprovar"
            if rascunho
            else f"não há {nome}@{versao}: veja as versões guardadas"
        )
    antes = await conn.scalar(select(c.versao).where(c.nome == nome, c.em_uso == 1))
    await conn.execute(update(t).where(c.nome == nome, c.em_uso == 1).values(em_uso=0))
    novos: dict[str, Any] = {"em_uso": 1, "arquivado": 0}
    if not linha["aprovado_em"]:
        novos |= {"aprovado_em": time.time(), "aprovado_por": quem}
    await conn.execute(update(t).where(c.nome == nome, c.versao == versao).values(**novos))
    await podar(conn, t, nome)
    return {"nome": nome, "versao": versao, "situacao": "aprovado", "antes": antes}


async def descartar(conn: AsyncConnection, t: Table, nome: str, versao: int) -> None:
    c = t.c
    feito = await conn.execute(
        update(t)
        .where(c.nome == nome, c.versao == versao, c.aprovado_em.is_(None), c.arquivado == 0)
        .values(arquivado=1)
    )
    if not feito.rowcount:
        raise NaoEncontrado(f"não há rascunho {nome}@{versao} para recusar")


async def arquivar(conn: AsyncConnection, t: Table, nome: str) -> None:
    """Tira da lista sem apagar: as versões ficam, e salvar de novo traz o nome de volta."""
    c = t.c
    feito = await conn.execute(
        update(t).where(c.nome == nome, c.arquivado == 0).values(arquivado=1, em_uso=0)
    )
    if not feito.rowcount:
        raise NaoEncontrado(f"{nome!r} não existe entre os seus")


async def podar(conn: AsyncConnection, t: Table, nome: str) -> int:
    """Ficam as últimas aprovadas e a que está em uso, mesmo que seja mais velha."""
    c = t.c
    linhas = (
        await conn.execute(
            select(c.versao, c.em_uso)
            .where(c.nome == nome, c.aprovado_em.is_not(None))
            .order_by(c.versao.desc())
        )
    ).all()
    if len(linhas) <= MANTER:
        return 0
    fora = [r.versao for r in linhas[MANTER:] if not r.em_uso]
    rascunho_velho = c.aprovado_em.is_(None) & (c.versao < linhas[MANTER - 1].versao)
    feito = await conn.execute(delete(t).where(c.nome == nome, c.versao.in_(fora) | rascunho_velho))
    return feito.rowcount or 0


async def rascunhos(conn: AsyncConnection, t: Table) -> list[dict[str, Any]]:
    """Rascunhos mais novos que a versão aprovada, para a fila do curador."""
    c = t.c
    aprovadas = (
        select(c.nome, func.max(c.versao).label("versao"))
        .where(c.aprovado_em.is_not(None))
        .group_by(c.nome)
        .subquery()
    )
    linhas = await conn.execute(
        select(c.nome, func.max(c.versao).label("versao"))
        .outerjoin(aprovadas, aprovadas.c.nome == c.nome)
        .where(
            c.aprovado_em.is_(None),
            c.arquivado == 0,
            c.versao > func.coalesce(aprovadas.c.versao, 0),
        )
        .group_by(c.nome)
        .order_by(c.nome)
    )
    return [dict(r) for r in linhas.mappings()]


# --- Comparar -------------------------------------------------------------------------------


def lado_a_lado(antes: str, depois: str, contexto: int = 3) -> list[dict[str, Any]]:
    """Linhas pareadas, só os trechos que mudaram e um pouco em volta. ``tipo``: igual, muda,
    sai, entra ou pulo (linhas iguais omitidas)."""
    a, b = antes.splitlines(), depois.splitlines()
    saida: list[dict[str, Any]] = []
    fim_a = 0
    for grupo in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(contexto):
        if omitidas := grupo[0][1] - fim_a:
            saida.append({"tipo": "pulo", "linhas": omitidas})
        for tipo, i1, i2, j1, j2 in grupo:
            for k in range(max(i2 - i1, j2 - j1)):
                i, j = i1 + k, j1 + k
                tem_a, tem_b = i < i2, j < j2
                saida.append(
                    {
                        "tipo": "igual"
                        if tipo == "equal"
                        else "muda"
                        if tem_a and tem_b
                        else "sai"
                        if tem_a
                        else "entra",
                        "n_antes": i + 1 if tem_a else None,
                        "antes": a[i] if tem_a else None,
                        "n_depois": j + 1 if tem_b else None,
                        "depois": b[j] if tem_b else None,
                    }
                )
        fim_a = grupo[-1][2]
    if saida and fim_a < len(a):
        saida.append({"tipo": "pulo", "linhas": len(a) - fim_a})
    return saida


def unificado(antes: str, depois: str, de: str, para: str) -> str:
    """O mesmo em texto (diff unificado), para a IA ler."""
    return "\n".join(
        difflib.unified_diff(antes.splitlines(), depois.splitlines(), de, para, lineterm="")
    )
