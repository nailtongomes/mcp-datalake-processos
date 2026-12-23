"""Do pedido à entrega, em palavras de cliente (D-115).

Um pedido passa por duas tabelas (solicitação e fila) e por uma dúzia de estados internos. Quem
pediu só precisa de quatro: ``pronto``, ``capturando``, ``em_analise`` ou ``nao_deu``, com o
motivo e quanto costuma levar.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import pausas, pedidos
from .schema import pausas as pausas_t
from .schema import pedidos as fila
from .schema import solicitacoes

DIA = 86_400
PRONTO, CAPTURANDO, EM_ANALISE, NAO_DEU = "pronto", "capturando", "em_analise", "nao_deu"
NAO_PEDIDO = "nao_pedido"  # só para quem lê sem pedir (D-143)
# Do que ainda pode mudar ao que já acabou: a situação do conjunto é a primeira que aparecer.
ORDEM = (CAPTURANDO, EM_ANALISE, NAO_PEDIDO, NAO_DEU, PRONTO)
AMOSTRA = 300  # últimas entregas olhadas para a previsão
AMOSTRA_MIN = 5  # com menos que isso, melhor não prometer
DEMORA = DIA  # sem histórico, um dia na fila já é demora


def situacao(estado: str, captura: str | None = None, liberado: bool = True) -> tuple[str, str]:
    """(situação, motivo) de uma solicitação. ``captura``: o estado do pedido na fila."""
    if estado == "pendente":
        return EM_ANALISE, "a equipe ainda vai aprovar o pedido"
    if estado == "recusada":
        return NAO_DEU, "recusado pela equipe"
    if estado == "disponivel" or captura == pedidos.ATENDIDO:
        if liberado:
            return PRONTO, ""
        return EM_ANALISE, "capturado; falta a equipe liberar na sua carteira"
    if captura == pedidos.RESERVADO:
        return CAPTURANDO, "um robô está capturando agora"
    if captura in (None, pedidos.ABERTO):
        return CAPTURANDO, "na fila dos robôs"
    return NAO_DEU, pedidos.DESFECHOS.get(captura or "", "não foi possível capturar")


def do_conjunto(situacoes: Iterable[str]) -> str:
    achadas = set(situacoes)
    return next((s for s in ORDEM if s in achadas), PRONTO)


async def tempos(conn: AsyncConnection) -> dict[str, dict[str, int]]:
    """Quanto cada peça costuma levar, em minutos, pelas últimas entregas. Peça com pouca
    amostra fica de fora."""
    f = fila.c
    linhas = await conn.execute(
        select(f.peca, f.criado_em, f.atendido_em)
        .where(f.estado == pedidos.ATENDIDO, f.atendido_em.is_not(None))
        .order_by(f.atendido_em.desc())
        .limit(AMOSTRA)
    )
    por_peca: dict[str, list[float]] = {}
    for peca, inicio, fim in linhas:
        por_peca.setdefault(peca, []).append(max(0.0, fim - inicio))
    saida = {}
    for peca, valores in por_peca.items():
        if len(valores) < AMOSTRA_MIN:
            continue
        valores.sort()
        saida[peca] = {
            "tipico_minutos": max(1, round(statistics.median(valores) / 60)),
            "ate_minutos": max(1, round(valores[int(0.95 * (len(valores) - 1))] / 60)),
        }
    return saida


def descrever(
    peca: str | None,
    estado: str,
    captura: str | None,
    pedido_em: float,
    medidos: dict[str, dict[str, int]],
    *,
    liberado: bool = True,
    pausa: tuple[str, float | None] | None = None,
    agora: float | None = None,
) -> dict[str, Any]:
    """O que se diz de uma peça pedida. ``previsao`` só existe enquanto se espera, e não com a fonte
    pausada: o tempo de costume não vale (D-177)."""
    agora = time.time() if agora is None else agora
    s, motivo = situacao(estado, captura, liberado)
    saida: dict[str, Any] = {"peca": peca, "situacao": s}
    if s == CAPTURANDO and pausa and captura != pedidos.RESERVADO:
        motivo = pausas.para_o_cliente(*pausa)
        saida["previsao"] = None
    elif s == CAPTURANDO:
        previsao = medidos.get(peca or "")
        limite = previsao["ate_minutos"] * 60 if previsao else DEMORA
        if agora - pedido_em > max(limite, 600):
            motivo += ", há mais tempo que o normal"
        saida["previsao"] = previsao
    if motivo:
        saida["motivo"] = motivo
    return saida


async def ultimos(
    conn: AsyncConnection,
    nomes: list[str],
    cliente: str | None,
    pecas: Iterable[str] | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Processo -> peça -> o pedido mais novo. O cliente vê só os dele: saber que outro pediu o
    processo é informação do outro (D-108). ``cliente=None``: a fila inteira."""
    f, s, w = fila.c, solicitacoes.c, pausas_t.c
    parada = (w.sistema == f.sistema) & pausas.valendo(time.time())
    if cliente is None:
        q = (
            select(
                f.id,
                f.entidade.label("numero"),
                f.peca,
                f.estado.label("captura"),
                f.criado_em,
                f.atualizado_em,
                w.motivo.label("parou"),
                w.ate,
            )
            .select_from(fila.outerjoin(pausas_t, parada))
            .where(f.entidade.in_(nomes), f.alvo == "")
            .order_by(f.id)
        )
    else:
        q = (
            select(
                s.id,
                s.numero,
                s.peca,
                s.estado,
                s.criado_em,
                f.estado.label("captura"),
                f.atualizado_em,
                w.motivo.label("parou"),
                w.ate,
            )
            .select_from(
                solicitacoes.outerjoin(fila, s.pedido_id == f.id).outerjoin(pausas_t, parada)
            )
            .where(s.cliente == cliente, s.numero.in_(nomes))
            .order_by(s.id)
        )
    aceitas = None if pecas is None else set(pecas)
    saida: dict[str, dict[str, dict[str, Any]]] = {}
    for r in (await conn.execute(q)).mappings():
        peca = r["peca"] or "dados"
        if aceitas is None or peca in aceitas:
            saida.setdefault(r["numero"], {})[peca] = {
                "id": r["id"],
                "estado": r.get("estado", "encaminhada"),
                "captura": r["captura"],
                "criado_em": r["criado_em"],
                "mudou_em": r["atualizado_em"] or r["criado_em"],
                "pausa": (r["parou"], r["ate"]) if r["parou"] else None,
            }
    return saida


async def andamento(
    conn: AsyncConnection, nomes: list[str], cliente: str | None
) -> dict[str, dict[str, Any]]:
    """Para quem não achou a ficha: o que já foi pedido e em que pé está."""
    feitos = await ultimos(conn, nomes, cliente)
    if not feitos:
        return {}
    medidos = await tempos(conn)
    saida = {}
    for nome, por_peca in feitos.items():
        # A ficha não está à vista: capturado, aqui, é o que a equipe ainda não liberou.
        itens = [
            descrever(
                peca,
                p["estado"],
                p["captura"],
                p["criado_em"],
                medidos,
                liberado=False,
                pausa=p["pausa"],
            )
            for peca, p in por_peca.items()
        ]
        saida[nome] = {"situacao": do_conjunto(i["situacao"] for i in itens), "pedidos": itens}
    return saida
