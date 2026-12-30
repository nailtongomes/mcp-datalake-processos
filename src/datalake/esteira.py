"""A esteira do fiscal (D-326): a correção que só acrescenta entra sozinha, se o dono não recusar.

Vale para o que o fiscal propõe, parser ou regra de indicador. A proposta segura ganha um prazo e
aparece em Hoje; passado o prazo, é avaliada de novo e entra. A que muda ou tira um valor já lido
espera o dono. Uma por vez, e a seguinte só depois que o vigia terminar de olhar a anterior. Se uma
piorar, ela volta e a esteira para. Uma linha só em ``aprovacoes_automaticas`` diz se está parada.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Float, Table, and_, cast, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import fiscal, propostas, regras, releitura, sinais, trocas
from .erros import Conflito, NaoEncontrado
from .pausas import BRASIL
from .schema import (
    aprovacoes_automaticas,
    auditoria,
    brutos,
    conferencias,
    limpos,
    regras_indicadores,
    trilha_sinais,
)
from .schema import propostas as scripts_propostos
from .schema import sinais as problemas

if TYPE_CHECKING:
    from .servicos import Servicos

log = logging.getLogger(__name__)
DIA = 86_400
PRAZO = 3 * DIA
A_CADA = 600  # segundos
QUEM = trocas.ESTEIRA
PARSER, REGRA = "parser", "regra"
Aprovar = Callable[[int, str], Awaitable[dict[str, Any]]]


# --- O prazo ---------------------------------------------------------------------------------


def marca(motivo: str | None, agora: float | None = None) -> dict[str, Any]:
    """O que fica na avaliação: quando entra, ou por que espera o dono."""
    if motivo:
        return {"esteira": {"espera_voce": motivo}}
    return {"esteira": {"entra_em": (time.time() if agora is None else agora) + PRAZO}}


def em_palavras(m: dict[str, Any]) -> str:
    """O mesmo, para quem propôs ler na resposta."""
    if motivo := m.get("espera_voce"):
        return f"espera o dono decidir: {motivo}"
    dia = datetime.fromtimestamp(m["entra_em"], BRASIL)
    return f"entra sozinha em {dia:%d/%m às %H:%M}, se o dono não recusar"


def por_que_nao_regra(
    medida: dict[str, Any], existe: bool, novos: Iterable[str] = ()
) -> str | None:
    """O que impede a regra de entrar sozinha. ``None``: só acrescenta, medido na base toda."""
    if not existe:
        return "é um indicador novo, e não uma correção"
    if novos := list(novos):
        return f"cria um tipo novo: {', '.join(novos)}"
    if medida["perdem"]:
        return f"{medida['perdem']} processo(s) perderiam o indicador"
    if medida["mudam"]:
        return f"muda o valor em {medida['mudam']} processo(s)"
    if medida["fichas"] < medida["na_base"]:
        return f"só deu tempo de medir {medida['fichas']} de {medida['na_base']} processos"
    if not medida["ganham"]:
        return "não acrescenta nada em nenhum processo"
    return None


def _entra_em(t: Table) -> Any:
    return cast(func.json_extract(t.c.avaliacao, "$.esteira.entra_em"), Float)


async def esperando(conn: AsyncConnection) -> list[dict[str, Any]]:
    """As que têm prazo correndo, da que entra primeiro à última."""
    p, r = scripts_propostos, regras_indicadores
    saida = []
    q = select(p.c.id, p.c.nome, p.c.versao, p.c.avaliacao, _entra_em(p).label("em"))
    q = q.where(p.c.estado == propostas.AVALIADA, _entra_em(p).is_not(None))
    for x in await conn.execute(q):
        ganha = (x.avaliacao.get("backtest") or {}).get("ganha") or {}
        resolve = (x.avaliacao.get("pendencias") or {}).get("resolve", 0)
        partes = [f"{campo} em {n}" for campo, n in list(ganha.items())[:3]]
        partes += [f"{resolve} captura(s) paradas"] if resolve else []
        item = {"tipo": PARSER, "id": x.id, "nome": x.nome, "versao": x.versao}
        saida.append(
            {**item, "ganha": ", ".join(partes) or "lê mais que o atual", "entra_em": x.em}
        )
    q2 = select(r.c.id, r.c.indicador, r.c.versao, r.c.avaliacao, _entra_em(r).label("em"))
    q2 = q2.where(r.c.estado == regras.RASCUNHO, _entra_em(r).is_not(None))
    for x in await conn.execute(q2):
        item = {"tipo": REGRA, "id": x.id, "nome": x.indicador, "versao": x.versao}
        ganha = f"{x.avaliacao['ganham']} processo(s)"
        saida.append({**item, "ganha": ganha, "entra_em": x.em})
    return sorted(saida, key=lambda x: x["entra_em"])


async def anotar(conn: AsyncConnection, tipo: str, codigo: int, dados: dict[str, Any]) -> None:
    t = scripts_propostos if tipo == PARSER else regras_indicadores
    atual = await conn.scalar(select(t.c.avaliacao).where(t.c.id == codigo))
    await conn.execute(
        update(t).where(t.c.id == codigo).values(avaliacao={**(atual or {}), **dados})
    )


# --- Parar e seguir --------------------------------------------------------------------------


async def parada(conn: AsyncConnection) -> dict[str, Any] | None:
    t = aprovacoes_automaticas.c
    q = select(t.parada_em, t.parada_por, t.quem).where(t.script == trocas.TODA_A_ESTEIRA)
    r = (await conn.execute(q)).first()
    return None if r is None else {"em": r.parada_em, "por": r.parada_por, "quem": r.quem}


async def ligar(conn: AsyncConnection, ligada: bool, quem: str, motivo: str | None = None) -> None:
    """Religar devolve o prazo inteiro a quem esperava: três dias para ver com calma."""
    if ligada:
        t = aprovacoes_automaticas
        await conn.execute(t.delete().where(t.c.script == trocas.TODA_A_ESTEIRA))
        for x in await esperando(conn):
            await anotar(conn, x["tipo"], x["id"], marca(None))
        return
    await trocas.parar_esteira(conn, quem, motivo or "parada pelo dono")


# --- Andar -----------------------------------------------------------------------------------


async def andar(
    servicos: Servicos, aprovar: Aprovar, trava: asyncio.Lock, agora: float | None = None
) -> dict[str, Any] | None:
    """Põe em uso a primeira cujo prazo venceu. ``None``: nada andou. ``trava``: a mesma de quem
    aprova no painel, para as duas trocas não se cruzarem."""
    agora = time.time() if agora is None else agora
    async with servicos.db.leitura() as conn:
        if await parada(conn) or await releitura.parada(conn, servicos.biblioteca):
            return None
        vencidas = [x for x in await esperando(conn) if x["entra_em"] <= agora]
        em_teste = any(
            t["automatica"] and t["em_uso"] and t["situacao"] == trocas.OBSERVANDO
            for t in await trocas.recentes(conn, trocas.PRAZO / DIA)
        )
    for x in vencidas:
        if x["tipo"] == PARSER and em_teste:
            continue  # o vigia ainda olha a troca anterior
        try:
            async with trava:
                feito = await _entrar(servicos, x, aprovar)
        except (Conflito, NaoEncontrado, ValueError) as erro:
            async with servicos.db.escrita(fundo=True) as conn:
                await anotar(conn, x["tipo"], x["id"], marca(str(erro)[:300]))
            log.info("esteira: %s@%s espera o dono: %s", x["nome"], x["versao"], erro)
            continue
        return {**x, **feito}
    return None


async def _entrar(servicos: Servicos, x: dict[str, Any], aprovar: Aprovar) -> dict[str, Any]:
    if x["tipo"] == PARSER:
        return await aprovar(x["id"], QUEM)
    bib = servicos.biblioteca
    async with servicos.db.leitura() as conn:
        p = await regras.obter(conn, x["id"])
        # A base andou nestes três dias: mede de novo antes de valer.
        medida = await regras.medir(
            conn, servicos.executor, bib, p["indicador"], p["definicao"], regras.MAX_FICHAS
        )
    if motivo := por_que_nao_regra(
        medida,
        regras.existe(bib, p["indicador"]),
        regras.tipos_novos(bib, p["indicador"], p["definicao"]),
    ):
        raise Conflito(motivo)
    feito = await servicos.trocar_regra(QUEM, codigo=x["id"])
    async with servicos.db.escrita(fundo=True) as conn:
        await anotar(conn, REGRA, x["id"], {"entrou": {"ganham": medida["ganham"]}})
        await conn.execute(
            insert(auditoria).values(
                quando=time.time(),
                quem=QUEM,
                acao="aprovar_regra",
                alvo=f"{p['indicador']}:{x['id']}",
                detalhes=feito,
            )
        )
    return feito


async def laco(
    servicos: Servicos, aprovar: Aprovar, trava: asyncio.Lock, parar: asyncio.Event
) -> None:
    while not parar.is_set():
        try:
            if feito := await andar(servicos, aprovar, trava):
                log.info("esteira: entrou %s@%s", feito["nome"], feito["versao"])
        except Exception:
            log.exception("falha na esteira")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), A_CADA)


# --- O resultado, em um número ---------------------------------------------------------------


async def regras_que_entraram(conn: AsyncConnection, desde: float) -> list[dict[str, Any]]:
    r = regras_indicadores.c
    q = select(r.id, r.indicador, r.versao, r.avaliacao, r.decidido_em).where(
        r.estado == regras.ATIVA, r.decidido_por == QUEM, r.decidido_em >= desde
    )
    return [
        {
            "id": x.id,
            "indicador": x.indicador,
            "versao": x.versao,
            "ganham": (x.avaliacao.get("entrou") or x.avaliacao)["ganham"],
            "em": x.decidido_em,
        }
        for x in await conn.execute(q.order_by(r.decidido_em.desc()))
    ]


async def _corrigidos_por_parser(
    conn: AsyncConnection, desde: float
) -> list[tuple[float, str, set[str]]]:
    """``(quando entrou, quem deixou, processos)``: os que já estavam na base e ganharam dado
    quando a correção do fiscal entrou."""
    p, v, b = scripts_propostos.c, limpos.c, brutos.c
    saida = []
    trocas_feitas = await conn.execute(
        select(p.nome, p.versao, p.decidido_em, p.decidido_por).where(
            p.estado == propostas.APROVADA,
            p.decidido_em >= desde,
            func.json_extract(p.avaliacao, "$.esteira").is_not(None),
            func.json_extract(p.avaliacao, "$.reversao").is_(None),
        )
    )
    for t in trocas_feitas.all():
        nomes = await conn.scalars(
            select(v.entidade)
            .join(brutos, b.id == v.bruto_id)
            .where(
                and_(v.script == t.nome, v.script_versao == t.versao),
                v.publicado_em >= t.decidido_em,
                b.recebido_em < t.decidido_em,
            )
            .distinct()
        )
        quem = "sozinho" if t.decidido_por in trocas.SOZINHAS else "com_voce"
        saida.append((t.decidido_em, quem, set(nomes)))
    return saida


async def _resultado(
    conn: AsyncConnection, dias: int, desde: float, parsers: list[tuple[float, str, set[str]]]
) -> dict[str, Any]:
    """O que o fiscal rendeu nos últimos ``dias``: processos corrigidos sem o dono, e quanto do que
    ele achou não procedia."""
    c, s, t = conferencias.c, problemas.c, trilha_sinais.c
    feitos: dict[str, set[str]] = {"sozinho": set(), "com_voce": set()}
    for quando, quem, nomes in parsers:
        if quando >= desde:
            feitos[quem] |= nomes
    r = regras_indicadores.c
    por_regra = {"sozinho": 0, "com_voce": 0}
    for x in await conn.execute(
        select(r.avaliacao, r.decidido_por).where(
            r.estado == regras.ATIVA,
            r.decidido_em >= desde,
            func.json_extract(r.avaliacao, "$.esteira").is_not(None),
        )
    ):
        quem = "sozinho" if x.decidido_por == QUEM else "com_voce"
        por_regra[quem] += (x.avaliacao.get("entrou") or x.avaliacao)["ganham"]
    do_fiscal = and_(s.criado_em >= desde, func.json_extract(s.contexto, "$.fiscal").is_not(None))
    falsos = select(t.sinal_id).where(t.sinal_id == s.id, t.fase == sinais.NAO_PROCEDE).exists()
    achados = (
        await conn.execute(
            select(func.count(), func.count().filter(falsos))
            .select_from(problemas)
            .where(do_fiscal)
        )
    ).one()
    vistos: dict[str, dict[str, int]] = {}
    for g in await conn.execute(
        select(c.por, c.resultado, func.count().label("n"))
        .where(c.quando >= desde)
        .group_by(c.por, c.resultado)
    ):
        grupo = vistos.setdefault(g.por, {"vistos": 0, "com_defeito": 0})
        grupo["vistos"] += g.n
        grupo["com_defeito"] += g.n if g.resultado == fiscal.DEFEITO else 0
    return {
        "dias": dias,
        "corrigidos_sem_voce": len(feitos["sozinho"]) + por_regra["sozinho"],
        "corrigidos_com_o_seu_sim": len(feitos["com_voce"]) + por_regra["com_voce"],
        "achados": achados[0],
        "nao_procedem": achados[1],
        "conferidos": vistos,
    }


async def situacao(conn: AsyncConnection) -> dict[str, Any]:
    semana, mes = (time.time() - dias * DIA for dias in (7, 30))
    parsers = await _corrigidos_por_parser(conn, mes)
    return {
        "parada": await parada(conn),
        "esperando": await esperando(conn),
        "semana": await _resultado(conn, 7, semana, parsers),
        "mes": await _resultado(conn, 30, mes, parsers),
    }
