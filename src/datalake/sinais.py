"""Sinais de melhoria (D-42).

Quem consome a ficha (agente via MCP/API, pessoa, robô) registra o que achou errado ou
faltando. O sinal vira item da lista de melhorias da telemetria (só a contagem é pública) e
fica para a curadoria ler, corrigir e resolver. É o canal de volta de quem usa o dado.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from .pipeline import Conflito, NaoEncontrado
from .schema import grupos, propostas, sinais, trilha_sinais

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


async def recentes(conn: AsyncConnection, autor: str, desde: float) -> int:
    q = select(func.count()).select_from(sinais)
    n = await conn.scalar(q.where(sinais.c.autor == autor, sinais.c.criado_em >= desde))
    return int(n or 0)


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


async def registrar_evento(
    conn: AsyncConnection,
    sinal_id: int,
    autor: str,
    fase: str,
    nota: str | None = None,
    resposta: str | None = None,
    grupo_id: int | None = None,
    proposta_id: int | None = None,
    responsavel: str | None = None,
    dono: str | None = None,
) -> None:
    for tabela, chave in ((grupos, grupo_id), (propostas, proposta_id)):
        if (
            chave is not None
            and await conn.scalar(select(tabela.c.id).where(tabela.c.id == chave)) is None
        ):
            raise NaoEncontrado("grupo ou proposta inexistente")
    await conn.execute(
        insert(trilha_sinais).values(
            sinal_id=sinal_id,
            autor=autor,
            fase=fase,
            nota=nota,
            resposta=resposta,
            grupo_id=grupo_id,
            proposta_id=proposta_id,
            responsavel=responsavel,
            dono=dono,
            quando=time.time(),
        )
    )


async def acompanhar(
    conn: AsyncConnection, sinal_id: int, dono: str | None = None
) -> dict[str, Any]:
    """A projeção do cliente nunca inclui a resolução interna ou a impressão do autor."""
    t = trilha_sinais.c
    q = select(sinais.c.estado).where(sinais.c.id == sinal_id)
    if dono is not None:
        q = q.where(select(t.id).where(t.sinal_id == sinal_id, t.dono == dono).exists())
    estado = await conn.scalar(q)
    if estado is None:
        raise NaoEncontrado("sinal não encontrado")
    campos = [t.fase, t.quando, t.resposta]
    if dono is None:
        campos.extend([t.autor, t.responsavel, t.nota, t.grupo_id, t.proposta_id])
    eventos = await conn.execute(
        select(*campos).where(t.sinal_id == sinal_id).order_by(t.id.desc()).limit(100)
    )
    historico = [dict(r) for r in eventos.mappings()]
    return {"id": sinal_id, "estado": estado, "historico": historico}


async def atualizar(
    conn: AsyncConnection,
    sinal_id: int,
    autor: str,
    fase: str,
    nota: str,
    grupo_id: int | None,
    proposta_id: int | None,
    responsavel: str | None,
) -> None:
    atual = await acompanhar(conn, sinal_id)
    anterior = atual["historico"][0]["fase"] if atual["historico"] else ABERTO
    if atual["estado"] == RESOLVIDO:
        if fase != "reaberto":
            raise Conflito("reabra o sinal antes de investigar")
        if not atual["historico"]:
            legado = (
                await conn.execute(
                    select(sinais.c.resolucao, sinais.c.resolvido_em).where(sinais.c.id == sinal_id)
                )
            ).one()
            await conn.execute(
                insert(trilha_sinais).values(
                    sinal_id=sinal_id,
                    autor="legado",
                    fase=RESOLVIDO,
                    nota=legado.resolucao,
                    quando=legado.resolvido_em or time.time(),
                )
            )
        await conn.execute(
            update(sinais)
            .where(sinais.c.id == sinal_id)
            .values(estado=ABERTO, resolucao=None, resolvido_em=None)
        )
    elif fase == "reaberto":
        raise Conflito("sinal já aberto")
    elif fase == "validacao" and anterior not in ("diagnosticado", "correcao_proposta"):
        raise Conflito("registre o diagnóstico antes da validação")
    elif fase == "correcao_proposta" and proposta_id is None:
        raise ValueError("informe proposta_id")
    await registrar_evento(
        conn,
        sinal_id,
        autor,
        fase,
        nota,
        grupo_id=grupo_id,
        proposta_id=proposta_id,
        responsavel=responsavel or autor,
    )
