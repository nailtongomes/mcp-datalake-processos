"""Do pedido à entrega, em palavras de cliente (D-115).

Um pedido passa por duas tabelas (solicitação e fila) e por uma dúzia de estados internos. Quem
pediu só precisa de quatro: ``pronto``, ``capturando``, ``em_analise`` ou ``nao_deu``, com o
motivo e quanto costuma levar.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from . import atendimento, pausas, pedidos
from .schema import pedidos as fila
from .schema import solicitacoes

DIA = 86_400
PRONTO, CAPTURANDO, EM_ANALISE, NAO_DEU = "pronto", "capturando", "em_analise", "nao_deu"
NAO_PEDIDO = "nao_pedido"  # só para quem lê sem pedir (D-143)
# Do que ainda pode mudar ao que já acabou: a situação do conjunto é a primeira que aparecer.
ORDEM = (CAPTURANDO, EM_ANALISE, NAO_PEDIDO, NAO_DEU, PRONTO)
AMOSTRA = 1000  # últimas entregas olhadas para a previsão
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


Tempo = dict[str, int]


@dataclass(frozen=True)
class Fila:
    """Como anda a fila, fonte por fonte: quanto leva, o que está pausado e quem atende."""

    tempos: dict[tuple[str | None, str], Tempo] = field(default_factory=dict)
    paradas: dict[str, tuple[str, float | None]] = field(default_factory=dict)
    presenca: atendimento.Presenca = field(default_factory=atendimento.Presenca)

    def travada(self, sistema: str | None, tribunal: str | None) -> str | None:
        """Por que o pedido não anda agora, em palavras de cliente. ``None``: está andando."""
        if sistema in self.paradas:
            return pausas.para_o_cliente(*self.paradas[sistema])
        if self.presenca.atende(sistema, tribunal):
            return None
        visto = self.presenca.visto(sistema, tribunal)
        return "na fila, mas nenhum robô está atendendo este tribunal agora" + (
            f"; o último passou {pausas.quando(visto)}" if visto else ""
        )


async def fila_agora(conn: AsyncConnection, agora: float | None = None) -> Fila:
    agora = time.time() if agora is None else agora
    return Fila(
        await tempos(conn),
        {p["sistema"]: (p["motivo"], p["ate"]) for p in await pausas.atuais(conn, agora)},
        await atendimento.ler(conn, agora),
    )


async def tempos(conn: AsyncConnection) -> dict[tuple[str | None, str], Tempo]:
    """Quanto cada peça costuma levar **em cada fonte**, em minutos, pelas últimas entregas. O
    tempo de um tribunal não vale para outro: com pouca amostra, não se promete nada."""
    f = fila.c
    linhas = await conn.execute(
        select(f.sistema, f.peca, f.criado_em, f.atendido_em)
        .where(f.estado == pedidos.ATENDIDO, f.atendido_em.is_not(None))
        .order_by(f.atendido_em.desc())
        .limit(AMOSTRA)
    )
    por_fonte: dict[tuple[str | None, str], list[float]] = {}
    for sistema, peca, inicio, fim in linhas:
        por_fonte.setdefault((sistema, peca), []).append(max(0.0, fim - inicio))
    saida = {}
    for chave, valores in por_fonte.items():
        if len(valores) < AMOSTRA_MIN:
            continue
        valores.sort()
        saida[chave] = {
            "tipico_minutos": max(1, round(statistics.median(valores) / 60)),
            "ate_minutos": max(1, round(valores[int(0.95 * (len(valores) - 1))] / 60)),
        }
    return saida


def descrever(
    peca: str | None,
    estado: str,
    captura: str | None,
    pedido_em: float,
    andamento: Fila,
    *,
    sistema: str | None = None,
    tribunal: str | None = None,
    liberado: bool = True,
    agora: float | None = None,
) -> dict[str, Any]:
    """O que se diz de uma peça pedida. ``previsao`` só existe enquanto se espera, e só vale com a
    fila andando: com a fonte pausada (D-177) ou sem robô (D-181), vem ``parada``."""
    agora = time.time() if agora is None else agora
    s, motivo = situacao(estado, captura, liberado)
    saida: dict[str, Any] = {"peca": peca, "situacao": s}
    if s == CAPTURANDO:
        travada = None
        if captura == pedidos.ABERTO:
            travada = andamento.travada(sistema, tribunal)
        previsao = None if travada else andamento.tempos.get((sistema, peca or ""))
        saida["previsao"] = previsao
        if travada:
            motivo, saida["parada"] = travada, True
        elif agora - pedido_em > max(previsao["ate_minutos"] * 60 if previsao else DEMORA, 600):
            motivo += ", há mais tempo que o normal"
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
    f, s = fila.c, solicitacoes.c
    if cliente is None:
        q = (
            select(
                f.id,
                f.entidade.label("numero"),
                f.peca,
                f.estado.label("captura"),
                f.criado_em,
                f.atualizado_em,
                f.sistema,
                f.tribunal,
            )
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
                f.sistema,
                f.tribunal,
            )
            .select_from(solicitacoes.outerjoin(fila, s.pedido_id == f.id))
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
                "sistema": r["sistema"],
                "tribunal": r["tribunal"],
            }
    return saida


async def andamento(
    conn: AsyncConnection, nomes: list[str], cliente: str | None
) -> dict[str, dict[str, Any]]:
    """Para quem não achou a ficha: o que já foi pedido e em que pé está."""
    feitos = await ultimos(conn, nomes, cliente)
    if not feitos:
        return {}
    agora = await fila_agora(conn)
    saida = {}
    for nome, por_peca in feitos.items():
        # A ficha não está à vista: capturado, aqui, é o que a equipe ainda não liberou.
        itens = [
            descrever(
                peca,
                p["estado"],
                p["captura"],
                p["criado_em"],
                agora,
                sistema=p["sistema"],
                tribunal=p["tribunal"],
                liberado=False,
            )
            for peca, p in por_peca.items()
        ]
        saida[nome] = {"situacao": do_conjunto(i["situacao"] for i in itens), "pedidos": itens}
    return saida
