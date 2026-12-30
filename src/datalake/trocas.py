"""A troca de um parser: quando vale sem esperar o curador (D-182) e o que se vê depois (D-183).

Aprovação automática é por parser e nasce desligada. Só passa o que apenas acrescenta: corrige um
parser que já existe, não tira nem muda valor em nenhuma captura guardada e lê algo a mais.

O vigia vale para toda troca, automática ou não: nas primeiras capturas que chegam, compara o que o
parser novo leu com o que o anterior leria **da mesma captura**. O site ter mudado não confunde.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from . import propostas
from .biblioteca import LIXO, Script
from .db import inserir
from .isolamento import AvaliacaoInterrompida, Isolado
from .pipeline import Conflito, NaoEncontrado
from .reanalise import backtest
from .schema import aprovacoes_automaticas, brutos, scripts
from .schema import propostas as tabela

if TYPE_CHECKING:
    from .servicos import Servicos

log = logging.getLogger(__name__)
DIA = 86_400
QUEM = "aprovação automática"
ESTEIRA = "esteira do fiscal"  # entrou porque o prazo venceu sem recusa (D-326)
SOZINHAS = (QUEM, ESTEIRA)
TODA_A_ESTEIRA = "*"
MIN_CAPTURAS = 5  # sem captura guardada para comparar, quem decide é uma pessoa
PRIMEIRAS = 20  # capturas lidas sem piora encerram a observação
A_CADA_CAPTURAS = 5  # confere de novo a cada tantas que chegam
A_CADA = 600  # segundos
PRAZO = 7 * DIA
OBSERVANDO, OK, PIOROU, DESFEITA = "observando", "ok", "piorou", "desfeita"


# --- Aprovação automática -------------------------------------------------------------------


def por_que_nao(avaliacao: dict[str, Any], corrige: bool) -> str | None:
    """O que impede a proposta de valer sozinha, em palavras. ``None``: é segura."""
    teste = avaliacao.get("backtest") or {}
    contagem = teste.get("contagem") or {}
    if not avaliacao.get("aprovavel"):
        return "; ".join(avaliacao.get("bloqueios") or []) or "a avaliação tem bloqueios"
    if avaliacao.get("tipo") == LIXO:
        return "ele decide o que é descartado: quem aprova é uma pessoa"
    if not corrige:
        return "é um parser novo, não uma correção"
    comparadas = teste.get("capturas", 0) - contagem.get("ignorado", 0)
    if comparadas < MIN_CAPTURAS:
        return f"só {comparadas} captura(s) guardada(s) para comparar; o mínimo é {MIN_CAPTURAS}"
    if n := teste.get("valores_trocados", 0):
        return f"muda o valor de algum campo em {n} captura(s)"
    resolve = (avaliacao.get("pendencias") or {}).get("resolve", 0)
    if not (resolve or sum(contagem.get(k, 0) for k in ("mudou", "corrigiu", "novo"))):
        return "não lê nada além do que o atual já lê"
    return None


async def ligar(conn: AsyncConnection, nome: str, ligada: bool, quem: str) -> None:
    t = aprovacoes_automaticas
    if not ligada:
        await conn.execute(delete(t).where(t.c.script == nome))
        return
    dados = {"quem": quem[:40], "desde": time.time(), "parada_em": None, "parada_por": None}
    await conn.execute(
        inserir(conn, t)
        .values(script=nome, **dados)
        .on_conflict_do_update(index_elements=["script"], set_=dados)
    )


async def ligadas(conn: AsyncConnection) -> list[dict[str, Any]]:
    t = aprovacoes_automaticas
    q = select(t).where(t.c.script != TODA_A_ESTEIRA).order_by(t.c.script)
    return [dict(r) for r in (await conn.execute(q)).mappings()]


async def parar_esteira(conn: AsyncConnection, quem: str, motivo: str) -> None:
    agora = time.time()
    dados = {"quem": quem[:40], "desde": agora, "parada_em": agora, "parada_por": motivo[:500]}
    await conn.execute(
        inserir(conn, aprovacoes_automaticas)
        .values(script=TODA_A_ESTEIRA, **dados)
        .on_conflict_do_update(index_elements=["script"], set_=dados)
    )


async def vale_para(conn: AsyncConnection, nome: str) -> bool:
    t = aprovacoes_automaticas.c
    return bool(await conn.scalar(select(t.script).where(t.script == nome, t.parada_em.is_(None))))


# --- O que foi trocado -----------------------------------------------------------------------


def _resumo(p: dict[str, Any]) -> dict[str, Any]:
    a = p["avaliacao"]
    anterior = (a.get("reavaliacao") or {}).get("anterior") or {}
    vigia = a.get("vigia") or {}
    return {
        "id": p["id"],
        "script": p["nome"],
        "versao": p["versao"],
        "anterior": anterior.get("versao"),
        "em": p["decidido_em"],
        "automatica": p["decidido_por"] in SOZINHAS,
        "desfeita": "reversao" in a,
        "situacao": vigia.get("situacao") or OBSERVANDO,
        "capturas": vigia.get("capturas", 0),
        **({"piora": vigia["piora"]} if vigia.get("piora") else {}),
    }


async def _aprovadas(conn: AsyncConnection, desde: float) -> list[dict[str, Any]]:
    c = tabela.c
    linhas = await conn.execute(
        select(c.id, c.nome, c.tipo, c.versao, c.sha, c.decidido_em, c.decidido_por, c.avaliacao)
        .where(c.estado == propostas.APROVADA, c.decidido_em >= desde)
        .order_by(c.decidido_em.desc(), c.id.desc())
    )
    return [dict(r) for r in linhas.mappings()]


async def recentes(conn: AsyncConnection, dias: float = 30) -> list[dict[str, Any]]:
    """As trocas de parser dos últimos ``dias``, com o que o vigia achou. A observação de quem já
    foi substituído acabou."""
    vistos: set[str] = set()
    saida = []
    for p in await _aprovadas(conn, time.time() - dias * DIA):
        r = _resumo(p)
        r["em_uso"] = not r["desfeita"] and p["nome"] not in vistos
        if not r["desfeita"]:
            vistos.add(p["nome"])
        if r["situacao"] == OBSERVANDO and (not r["em_uso"] or r["anterior"] is None):
            r["situacao"] = None
        saida.append(r)
    return saida


async def observada(conn: AsyncConnection, nome: str) -> bool:
    """A última troca deste parser ainda está em observação?"""
    return any(
        r["script"] == nome and r["em_uso"] and r["situacao"] == OBSERVANDO
        for r in await recentes(conn, PRAZO / DIA)
    )


# --- O vigia ---------------------------------------------------------------------------------


def _pioras(teste: dict[str, Any], aceitas: set[str]) -> str | None:
    partes = []
    if n := teste["piorou"]:
        partes.append(f"{n} captura(s) que o anterior lia e este não lê")
    if saem := {k: n for k, n in teste["perde"].items() if k not in aceitas}:
        partes.append(
            "deixa de trazer " + ", ".join(f"{k} em {n} captura(s)" for k, n in saem.items())
        )
    return "; ".join(partes) or None


async def _gravar(servicos: Servicos, pid: int, vigia: dict[str, Any]) -> None:
    async with servicos.db.escrita(fundo=True) as conn:
        a = await conn.scalar(select(tabela.c.avaliacao).where(tabela.c.id == pid))
        await conn.execute(
            update(tabela).where(tabela.c.id == pid).values(avaliacao={**(a or {}), "vigia": vigia})
        )


async def _conferir(
    servicos: Servicos, p: dict[str, Any], atual: Script, agora: float
) -> dict[str, Any] | None:
    """Uma volta do vigia numa troca. ``None``: nada novo para olhar."""
    a = p["avaliacao"]
    antes = a.get("vigia") or {}
    b = brutos.c
    chegaram = [b.recebido_em >= p["decidido_em"]]
    if atual.tipo != LIXO:  # o de lixo vale para qualquer captura
        chegaram.append(b.tipo == atual.tipo)
    if atual.formatos:
        chegaram.append(b.formato.in_(atual.formatos))
    async with servicos.db.leitura() as conn:
        total = await conn.scalar(select(func.count()).select_from(brutos).where(*chegaram)) or 0
        base = (
            await conn.execute(
                select(scripts).where(
                    scripts.c.nome == p["nome"],
                    scripts.c.versao == a["reavaliacao"]["anterior"]["versao"],
                )
            )
        ).first()
    novas = total - antes.get("total", 0)
    venceu = agora - p["decidido_em"] > PRAZO
    esperou = novas and agora - antes.get("quando", p["decidido_em"]) > 3600
    if base is None or not (novas >= A_CADA_CAPTURAS or esperou or venceu):
        return None
    executor = Isolado(servicos.settings.script_timeout_seconds)
    referencia = Isolado(servicos.settings.script_timeout_seconds)
    try:
        async with asyncio.timeout(90):
            teste = await backtest(
                servicos.db,
                servicos.biblioteca,
                executor,
                atual,
                dict(base._mapping),
                2 * PRIMEIRAS,
                referencia=referencia,
                desde=p["decidido_em"],
            )
    finally:
        await asyncio.gather(executor.fechar(), referencia.fechar())
    contagem = teste["contagem"]
    # O que nenhum dos dois entende não diz nada sobre a troca.
    lidas = sum(contagem.get(k, 0) for k in ("igual", "mudou", "piorou", "corrigiu", "novo"))
    aceitas = set((a["reavaliacao"].get("backtest") or {}).get("perde") or {})
    piora = _pioras(teste, aceitas)
    situacao = PIOROU if piora else OK if lidas >= PRIMEIRAS or venceu else OBSERVANDO
    return {
        "situacao": situacao,
        "capturas": lidas,
        "total": total,
        "quando": agora,
        **({"piora": piora, "exemplos": teste["exemplos"].get("piorou", [])} if piora else {}),
    }


async def vigiar(servicos: Servicos, agora: float | None = None) -> list[dict[str, Any]]:
    """Confere as trocas em observação. A que piorou volta sozinha, se entrou sozinha; se foi o
    curador que aprovou, ele é avisado e decide."""
    agora = time.time() if agora is None else agora
    async with servicos.db.leitura() as conn:
        abertas = await _aprovadas(conn, agora - PRAZO - DIA)
    saida = []
    for p in abertas:
        atual = servicos.biblioteca.scripts.get(p["nome"])
        r = _resumo(p)
        if r["situacao"] != OBSERVANDO or r["desfeita"] or r["anterior"] is None:
            continue
        if atual is None or atual.sha != p["sha"]:  # outra versão já tomou o lugar
            continue
        try:
            vigia = await _conferir(servicos, p, atual, agora)
        except (AvaliacaoInterrompida, TimeoutError):
            log.warning("vigia: %s@%s não terminou; tenta na próxima", p["nome"], p["versao"])
            continue
        if vigia is None:
            continue
        if vigia["situacao"] == PIOROU and r["automatica"]:
            vigia = await _desfazer(servicos, p["id"], vigia)
        else:
            await _gravar(servicos, p["id"], vigia)
        saida.append({"id": p["id"], "script": f"{p['nome']}@{p['versao']}", **vigia})
    return saida


async def _desfazer(servicos: Servicos, pid: int, vigia: dict[str, Any]) -> dict[str, Any]:
    async with servicos.db.leitura() as conn:
        p = await propostas.obter(conn, pid)
    desfeita = {**vigia, "situacao": DESFEITA}
    p["avaliacao"]["vigia"] = desfeita
    try:
        await servicos.publicar(p, QUEM, f"o vigia desfez: {vigia['piora']}"[:500], None)
    except (Conflito, NaoEncontrado) as erro:  # a biblioteca mudou no meio: uma pessoa decide
        log.warning("vigia: não consegui desfazer %s@%s: %s", p["nome"], p["versao"], erro)
        await _gravar(servicos, pid, vigia)
        return vigia
    t = aprovacoes_automaticas
    motivo = f"v{p['versao']}: {vigia['piora']}"[:500]
    async with servicos.db.escrita(fundo=True) as conn:
        if p["decidido_por"] == ESTEIRA:
            await parar_esteira(conn, QUEM, f"{p['nome']} {motivo}")
        await conn.execute(
            update(t)
            .where(t.c.script == p["nome"])
            .values(parada_em=time.time(), parada_por=motivo)
        )
    return desfeita


async def laco(servicos: Servicos, parar: asyncio.Event) -> None:
    while not parar.is_set():
        try:
            for r in await vigiar(servicos):
                log.info("vigia da troca de parser: %s", r)
        except Exception:
            log.exception("falha ao vigiar as trocas de parser")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(parar.wait(), A_CADA)
