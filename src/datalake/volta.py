"""Desfazer etiqueta e visão pela auditoria (D-253).

Etiqueta e visão dizem o que cada cliente vê: um clique errado mostra ou esconde a carteira inteira.
Cada ação dessas entra na auditoria com ``volta`` nos detalhes. O que foi posto se reconhece pelo
autor e pela hora, que são os da ação; o que foi tirado fica guardado por ``PRAZO``."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import ColumnElement, delete, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .config import DIA
from .conhecimento import definir_visao
from .db import inserir
from .erros import Conflito, NaoEncontrado
from .schema import auditoria, etiquetas, etiquetas_retiradas

PRAZO = 30 * DIA
_E, _R = etiquetas.c, etiquetas_retiradas.c


async def abrir(conn: AsyncConnection, quem: str, acao: str, alvo: str) -> tuple[int, float]:
    """Registra a ação antes de fazê-la: número e hora, que marcam o que ela mexeu."""
    quando = time.time()
    linha = insert(auditoria).values(quando=quando, quem=quem, acao=acao, alvo=alvo[:300])
    return int((await conn.execute(linha.returning(auditoria.c.id))).scalar_one()), quando


async def fechar(conn: AsyncConnection, numero: int, mexeu: bool, detalhes: dict[str, Any]) -> None:
    detalhes = {**detalhes, "volta": True} if mexeu else detalhes
    await conn.execute(update(auditoria).where(auditoria.c.id == numero).values(detalhes=detalhes))


async def tirar(conn: AsyncConnection, numero: int, onde: ColumnElement[bool]) -> int:
    """Tira as etiquetas de ``onde`` e as guarda."""
    colunas = (_E.entidade, _E.etiqueta, _E.autor, _E.criado_em)
    guardar = select(literal(numero), *colunas).where(onde)
    nomes = ["acao", *(c.name for c in colunas)]
    await conn.execute(insert(etiquetas_retiradas).from_select(nomes, guardar))
    return (await conn.execute(delete(etiquetas).where(onde))).rowcount or 0


def tem_volta(acao: Any, agora: float) -> bool:
    d = acao.detalhes
    return isinstance(d, dict) and bool(d.get("volta")) and acao.quando > agora - PRAZO


async def desfazer(conn: AsyncConnection, numero: int) -> dict[str, Any]:
    a = (await conn.execute(select(auditoria).where(auditoria.c.id == numero))).first()
    if a is None:
        raise NaoEncontrado(f"não há ação {numero} na auditoria")
    if isinstance(a.detalhes, dict) and a.detalhes.get("desfeita_em"):
        raise Conflito("esta ação já foi desfeita")
    if not tem_volta(a, time.time()):
        raise Conflito(
            "esta ação não se desfaz por aqui: só etiqueta e visão, por 30 dias. "
            "Veja o manual do sucessor, em “Errei, e agora?”"
        )
    if a.acao == "visao":
        d = a.detalhes
        await definir_visao(conn, d["cliente"], d["etiqueta"], not d["ativa"])
        feito = {"visoes": 1}
    else:
        # Só o que a ação pôs: a etiqueta que o processo já tinha é de outra hora.
        postas = (_E.autor == a.quem, _E.criado_em == a.quando)
        guardadas = select(_R.entidade, _R.etiqueta, _R.autor, _R.criado_em).where(
            _R.acao == numero
        )
        saem = await conn.execute(delete(etiquetas).where(*postas))
        voltam = await conn.execute(
            inserir(conn, etiquetas)
            .from_select(["entidade", "etiqueta", "autor", "criado_em"], guardadas)
            .on_conflict_do_nothing()
        )
        await conn.execute(delete(etiquetas_retiradas).where(_R.acao == numero))
        feito = {"tiradas": max(saem.rowcount, 0), "devolvidas": max(voltam.rowcount, 0)}
    fim = {k: v for k, v in a.detalhes.items() if k != "volta"} | {"desfeita_em": time.time()}
    await conn.execute(update(auditoria).where(auditoria.c.id == numero).values(detalhes=fim))
    return {"acao": numero, "era": a.acao, "alvo": a.alvo, **feito}


async def podar(conn: AsyncConnection, agora: float) -> None:
    velhas = select(auditoria.c.id).where(auditoria.c.quando < agora - PRAZO)
    await conn.execute(delete(etiquetas_retiradas).where(_R.acao.in_(velhas)))
