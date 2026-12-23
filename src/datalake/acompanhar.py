"""Manter atualizado (D-117): recaptura periódica de um processo ou de tudo o que tem a etiqueta.

A regra só cria pedidos na fila de sempre: quem captura continua sendo o robô. O que a base já tem
dentro do prazo não é pedido de novo, venha de onde vier.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import delete, func, literal, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import pedidos
from .biblioteca import Biblioteca
from .chaves import CNJ_FORMATADO, problema_cnj
from .db import Database, inserir
from .schema import acompanhamentos, entidades, etiquetas
from .schema import pedidos as fila

DIA = 86_400
# Por varredura: uma etiqueta de 30 mil processos entra aos poucos, sem tomar a fila dos robôs.
MAX_POR_VEZ = 1_000
PRIORIDADE = -1  # depois de tudo o que alguém pediu
AUTOR = "acompanhamento"


def _alvos(etiqueta: str | None, numero: str | None) -> Any:
    if numero:
        return select(literal(numero).label("entidade"))
    return select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == etiqueta)


async def definir(
    conn: AsyncConnection,
    *,
    etiqueta: str | None,
    numero: str | None,
    dias: int,
    pecas: list[str],
    autor: str,
) -> int:
    """Cria ou muda a regra do alvo (uma por alvo). Devolve o id."""
    alvo = f"processo:{numero}" if numero else f"etiqueta:{etiqueta}"
    valores = {"dias": dias, "pecas": pecas, "autor": autor}
    codigo = await conn.scalar(
        inserir(conn, acompanhamentos)
        .values(alvo=alvo, etiqueta=etiqueta, entidade=numero, criado_em=time.time(), **valores)
        .on_conflict_do_update(index_elements=["alvo"], set_=valores)
        .returning(acompanhamentos.c.id)
    )
    assert codigo is not None
    return int(codigo)


async def remover(conn: AsyncConnection, codigo: int) -> str | None:
    alvo: str | None = await conn.scalar(
        delete(acompanhamentos)
        .where(acompanhamentos.c.id == codigo)
        .returning(acompanhamentos.c.alvo)
    )
    return alvo


async def previsto(
    conn: AsyncConnection, etiqueta: str | None, numero: str | None, dias: int, pecas: int
) -> dict[str, Any]:
    """O peso da regra nos robôs, para decidir antes de gravar."""
    n = (
        1
        if numero
        else await conn.scalar(
            select(func.count()).select_from(etiquetas).where(etiquetas.c.etiqueta == etiqueta)
        )
    )
    return {"processos": n or 0, "pedidos_por_dia": round((n or 0) * pecas / dias, 1)}


async def listar(conn: AsyncConnection) -> list[dict[str, Any]]:
    linhas = await conn.execute(select(acompanhamentos).order_by(acompanhamentos.c.id))
    saida = []
    for r in linhas.mappings().all():
        item = {k: v for k, v in r.items() if k not in ("alvo", "autor")}
        item["numero"] = item.pop("entidade")
        item |= await previsto(conn, r["etiqueta"], r["entidade"], r["dias"], len(r["pecas"]))
        saida.append(item)
    return saida


async def varrer(
    db: Database, bib: Biblioteca, codigo: int | None = None, agora: float | None = None
) -> dict[str, int]:
    """Pede o que venceu. Pode rodar quantas vezes for: pedido aberto não duplica, e o que falhou
    só é tentado de novo depois do prazo da regra. Escreve em blocos curtos, para não segurar o
    banco enquanto os robôs entregam."""
    agora = time.time() if agora is None else agora
    q = select(acompanhamentos)
    if codigo is not None:
        q = q.where(acompanhamentos.c.id == codigo)
    async with db.leitura() as conn:
        regras = (await conn.execute(q)).mappings().all()
    saida: dict[str, int] = {}
    restam = MAX_POR_VEZ
    for regra in regras:
        desde = agora - regra["dias"] * DIA
        criados = 0
        for peca in (p for p in regra["pecas"] if p in bib.pecas):
            async with db.leitura() as conn:
                nomes = await _a_tentar(conn, regra, peca, desde)
            for i in range(0, len(nomes), pedidos.LOTE_CONSULTA):
                if restam <= 0:
                    break
                bloco = [
                    pedidos.Novo(e, peca, prioridade=PRIORIDADE)
                    for e in nomes[i : i + pedidos.LOTE_CONSULTA]
                ]
                async with db.leitura() as conn:
                    vencidos = await pedidos.vencidos(conn, bib, bloco, desde)
                if not vencidos:
                    continue
                async with db.escrita(fundo=True) as conn:
                    r = await pedidos.criar(
                        conn, bib, vencidos[:restam], AUTOR, f"acompanhar-{regra['id']}"
                    )
                criados += r["criados"]
                restam -= r["criados"]
        async with db.escrita(fundo=True) as conn:
            await conn.execute(
                update(acompanhamentos)
                .where(acompanhamentos.c.id == regra["id"])
                .values(ultima_em=agora, ultimos_pedidos=criados)
            )
        saida[regra["alvo"]] = criados
    return saida


async def _a_tentar(conn: AsyncConnection, regra: Any, peca: str, desde: float) -> list[str]:
    """Os processos da regra sem pedido desta peça em aberto nem tentado dentro do prazo."""
    f = fila.c
    tentado = select(f.entidade).where(
        f.peca == peca,
        f.alvo == "",
        f.estado.in_(pedidos.EM_ABERTO) | (f.atualizado_em >= desde),
    )
    # Segredo de justiça: pedir de novo não resolve (D-114).
    restritos = select(entidades.c.entidade).where(
        func.json_extract(entidades.c.resumo, "$.campos.segredo_justica") == 1
    )
    alvos = _alvos(regra["etiqueta"], regra["entidade"]).subquery()
    nomes = await conn.scalars(
        select(alvos.c.entidade)
        .where(alvos.c.entidade.not_in(tentado), alvos.c.entidade.not_in(restritos))
        .order_by(alvos.c.entidade)
    )
    return [n for n in nomes if CNJ_FORMATADO.fullmatch(n) and not problema_cnj(n)]
