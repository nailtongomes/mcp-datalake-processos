"""Manter atualizado (D-117): recaptura periódica de um processo ou de tudo o que tem a etiqueta.

A regra só cria pedidos na fila de sempre: quem captura continua sendo o robô. O que a base já tem
dentro do prazo não é pedido de novo, venha de onde vier.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import and_, case, delete, func, literal, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import pedidos
from .biblioteca import Biblioteca
from .chaves import CNJ_FORMATADO, problema_cnj
from .conhecimento import normalizar_etiqueta
from .db import Database, inserir
from .leitura import (
    ARQUIVADA_DIAS,
    VELHA_DIAS,
    captura_que_conta,
    em_dia_desde,
    fora_da_descoberta,
)
from .schema import (
    ARQUIVADO,
    AUDIENCIA,
    acompanhamentos,
    brutos,
    entidades,
    etiquetas,
    indexado,
)
from .schema import pedidos as fila

DIA = 86_400
# Por varredura: uma etiqueta de 30 mil processos entra aos poucos, sem tomar a fila dos robôs.
MAX_POR_VEZ = 1_000
PRIORIDADE = -1  # depois de tudo o que alguém pediu
AUTOR = "acompanhamento"
# O pedido nasce quando o prazo vence, e o robô ainda precisa passar: só depois disto é atraso.
FOLGA_DIAS = 2


def importancia(agora: float) -> list[Any]:
    """Quem capturar primeiro (D-292): quem tem audiência marcada, depois quem andou há pouco, e por
    último o arquivado."""
    hoje = time.strftime("%Y-%m-%d", time.gmtime(agora))
    e = entidades.c
    return [
        case((indexado(AUDIENCIA) >= hoje, 0), else_=1),
        indexado(ARQUIVADO),
        e.ultimo_evento.desc().nulls_last(),
        e.entidade,
    ]


def _tentados(peca: str, desde: float) -> Any:
    f = fila.c
    return select(f.entidade).where(
        f.peca == peca,
        f.alvo == "",
        f.estado.in_(pedidos.EM_ABERTO) | (f.atualizado_em >= desde),
    )


async def velhas(
    conn: AsyncConnection, quantas: int, etiqueta: str | None = None, agora: float | None = None
) -> tuple[list[str], int]:
    """As fichas com captura velha, da mais importante à menos, e quantas ficam para depois. Fica de
    fora a que já tem pedido, a tentada dentro do prazo e o segredo de justiça."""
    agora = time.time() if agora is None else agora
    e = entidades.c
    q = select(e.entidade).where(
        *fora_da_descoberta(),
        e.entidade.op("GLOB")("[0-9]*-[0-9][0-9].[0-9][0-9][0-9][0-9].[0-9].*"),  # só processo
        ~em_dia_desde(agora),
        func.json_extract(e.resumo, "$.campos.segredo_justica").is_distinct_from(1),
        e.entidade.not_in(_tentados("capa", agora - VELHA_DIAS * DIA)),
    )
    if etiqueta:
        rotulo = normalizar_etiqueta(etiqueta)
        q = q.where(
            e.entidade.in_(select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == rotulo))
        )
    total = await conn.scalar(select(func.count()).select_from(q.subquery())) or 0
    nomes = await conn.scalars(q.order_by(*importancia(agora)).limit(quantas))
    return [n for n in nomes if not problema_cnj(n)], max(0, total - quantas)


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


async def em_dia(conn: AsyncConnection, agora: float) -> dict[str, int]:
    """Dos processos com regra, quantos foram vistos no prazo dela (D-354). O que não tem regra é
    trabalho entregue: não conta. Com duas regras, vale o prazo menor; o arquivado espera mais, como
    em ``varrer``. O segredo de justiça fica de fora: pedir de novo não resolve."""
    a, e, t, b = acompanhamentos.c, entidades.c, etiquetas.c, brutos.c
    arquivado = func.coalesce(indexado(ARQUIVADO), 0) == 1
    espera = case((and_(arquivado, a.dias < ARQUIVADA_DIAS), ARQUIVADA_DIAS), else_=a.dias)
    diretos = select(a.entidade.label("entidade"), a.dias.label("dias")).where(
        a.entidade.is_not(None)
    )
    pela_etiqueta = (
        select(t.entidade, espera)
        .select_from(acompanhamentos)
        .join(etiquetas, t.etiqueta == a.etiqueta)
        .outerjoin(entidades, e.entidade == t.entidade)
    )
    todos = union_all(diretos, pela_etiqueta).subquery()
    prazos = (
        select(todos.c.entidade, func.min(todos.c.dias).label("dias"))
        .group_by(todos.c.entidade)
        .subquery()
    )
    visto = (
        select(func.max(b.visto_em))
        .where(b.entidade == prazos.c.entidade, *captura_que_conta())
        .scalar_subquery()
    )
    q = (
        select(
            func.count(), func.count().filter(visto >= agora - (prazos.c.dias + FOLGA_DIAS) * DIA)
        )
        .select_from(prazos.outerjoin(entidades, e.entidade == prazos.c.entidade))
        .where(func.json_extract(e.resumo, "$.campos.segredo_justica").is_distinct_from(1))
    )
    total, no_prazo = (await conn.execute(q)).one()
    return {"total": total, "em_dia": no_prazo}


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
    parados = 0
    if etiqueta and dias < ARQUIVADA_DIAS:
        do_alvo = select(etiquetas.c.entidade).where(etiquetas.c.etiqueta == etiqueta)
        q = select(func.count()).select_from(entidades)
        q = q.where(entidades.c.entidade.in_(do_alvo), indexado(ARQUIVADO))
        parados = await conn.scalar(q) or 0
    por_dia = ((n or 0) - parados) / dias + parados / ARQUIVADA_DIAS
    saida = {"processos": n or 0, "pedidos_por_dia": round(por_dia * pecas, 1)}
    return {**saida, "arquivados": parados} if parados else saida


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
        # Na etiqueta, o arquivado espera mais. Quem pediu um processo só quer o prazo que disse.
        prazos: list[tuple[bool | None, int]] = [(None, regra["dias"])]
        if regra["etiqueta"] and regra["dias"] < ARQUIVADA_DIAS:
            prazos = [(False, regra["dias"]), (True, ARQUIVADA_DIAS)]
        criados = 0
        for (arquivados, dias), peca in (
            (z, p) for z in prazos for p in regra["pecas"] if p in bib.pecas
        ):
            desde = agora - dias * DIA
            async with db.leitura() as conn:
                nomes = await _a_tentar(conn, regra, peca, desde, arquivados)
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


async def _a_tentar(
    conn: AsyncConnection, regra: Any, peca: str, desde: float, arquivados: bool | None
) -> list[str]:
    """Os processos da regra sem pedido desta peça em aberto nem tentado dentro do prazo, do mais
    importante ao menos."""
    # Segredo de justiça: pedir de novo não resolve (D-114).
    restritos = select(entidades.c.entidade).where(
        func.json_extract(entidades.c.resumo, "$.campos.segredo_justica") == 1
    )
    alvos = _alvos(regra["etiqueta"], regra["entidade"]).subquery()
    q = (
        select(alvos.c.entidade)
        .select_from(alvos.outerjoin(entidades, entidades.c.entidade == alvos.c.entidade))
        .where(alvos.c.entidade.not_in(_tentados(peca, desde)), alvos.c.entidade.not_in(restritos))
    )
    if arquivados is not None:
        fechado = func.coalesce(indexado(ARQUIVADO), 0)
        q = q.where(fechado == int(arquivados))
    nomes = await conn.scalars(q.order_by(*importancia(time.time()), alvos.c.entidade))
    return [n for n in nomes if CNJ_FORMATADO.fullmatch(n) and not problema_cnj(n)]
