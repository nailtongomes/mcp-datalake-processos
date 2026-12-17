"""Sinais de melhoria (D-42).

Quem consome a ficha (agente via MCP/API, pessoa, robô) registra o que achou errado ou
faltando. O sinal vira item da lista de melhorias da telemetria (só a contagem é pública) e
fica para a curadoria ler, corrigir e resolver. É o canal de volta de quem usa o dado.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .pipeline import NaoEncontrado
from .schema import sinais

CATEGORIAS = (
    "dado_errado",  # a ficha diz algo que não bate com o tribunal
    "dado_faltando",  # campo, documento ou andamento que deveria estar e não está
    "desatualizado",  # a ficha está velha
    "erro",  # a API/MCP falhou ou respondeu algo estranho
    "lento",
    "sugestao",  # campo novo, indicador, formato de saída
)
ABERTO = "aberto"
RESOLVIDO = "resolvido"


async def registrar(
    conn: AsyncConnection,
    categoria: str,
    texto: str,
    autor: str,
    papel: str,
    entidade: str | None = None,
    chave: str | None = None,
    contexto: dict[str, Any] | None = None,
) -> int:
    if categoria not in CATEGORIAS:
        raise ValueError(f"categoria inválida: use {', '.join(CATEGORIAS)}")
    resultado = await conn.execute(
        insert(sinais).values(
            categoria=categoria,
            texto=texto,
            entidade=entidade,
            chave=chave,
            contexto=contexto,
            autor=autor,
            papel=papel,
            estado=ABERTO,
            criado_em=time.time(),
        )
    )
    chave_primaria = resultado.inserted_primary_key
    assert chave_primaria is not None
    return int(chave_primaria[0])


async def listar(
    conn: AsyncConnection, estado: str | None = ABERTO, limite: int = 100
) -> list[dict[str, Any]]:
    consulta = select(sinais).order_by(sinais.c.id.desc()).limit(limite)
    if estado:
        consulta = consulta.where(sinais.c.estado == estado)
    return [dict(linha._mapping) for linha in (await conn.execute(consulta)).all()]


async def resolver(conn: AsyncConnection, sinal_id: int, resolucao: str) -> None:
    feito = await conn.execute(
        update(sinais)
        .where(sinais.c.id == sinal_id, sinais.c.estado == ABERTO)
        .values(estado=RESOLVIDO, resolvido_em=time.time(), resolucao=resolucao)
    )
    if not feito.rowcount:
        raise NaoEncontrado("sinal não encontrado ou já resolvido")
