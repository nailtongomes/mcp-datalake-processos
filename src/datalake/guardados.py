"""O processo que ninguém usa vai para a base auxiliar, e volta quando faz falta (D-303, D-304).

O que manda é a tabela ``guardados``. Do processo guardado, o banco fica com a linha da ficha
(número, partes, resumo), as etiquetas, as anotações e os pedidos; no lugar do consolidado há uma
marca, que quem lê a coluna abre sem perceber (``compactado``). As capturas, as versões limpas, a
trilha e o índice dos textos saem do banco.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Sequence
from functools import partial
from typing import Any

from sqlalchemy import (
    Column,
    ColumnElement,
    Connection,
    String,
    delete,
    func,
    insert,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection

from . import compactado, estados, textos
from .auxiliar import Auxiliar, AuxiliarFora
from .config import DIA, Settings
from .db import Database, _direto
from .pedidos import EM_ABERTO
from .schema import (
    acessos,
    acompanhamentos,
    anotacoes,
    brutos,
    controles,
    correcoes,
    entidades,
    etiquetas,
    guardados,
    leituras,
    limpos,
    pedidos,
    referencias,
    resolucoes,
    respostas,
    solicitacoes,
    tamanhos,
)

log = logging.getLogger(__name__)

LEVA = 20_000  # processos por dia: uns minutos de fundo, e a base grande desce em semanas
LOTE = 20  # processos por gravação no banco
A_CADA = 7 * DIA  # com pouco a guardar, uma leva por semana: a cópia da auxiliar é inteira
# O que sai do banco, e a ordem das linhas. Na volta, nesta ordem: ``limpos`` cita ``brutos``.
TABELAS = {"brutos": "id", "limpos": "id", "eventos": "id", "lacunas": "codigo"}


# --- O que está parado -------------------------------------------------------------------------


def _em_uso(nome: Column[str], desde: Any) -> ColumnElement[bool]:
    """Alguém abriu, mexeu ou pediu depois de ``desde`` (segundos), ou o processo é acompanhado."""
    dela = select(etiquetas.c.etiqueta).where(etiquetas.c.entidade == nome).correlate(nome.table)
    a, p, s = acompanhamentos.c, pedidos.c, solicitacoes.c
    dia = func.date(desde, "unixepoch", "-3 hours", type_=String)
    return or_(
        select(leituras.c.dia).where(leituras.c.entidade == nome, leituras.c.dia > dia).exists(),
        select(a.id).where(or_(a.entidade == nome, a.etiqueta.in_(dela))).exists(),
        select(p.id).where(p.entidade == nome, p.estado.in_(EM_ABERTO)).exists(),
        select(s.id).where(s.numero == nome, s.aberta.is_not(None)).exists(),
        select(controles.c.fonte).where(controles.c.entidade == nome).exists(),
        *(
            select(t.c.entidade).where(t.c.entidade == nome, t.c.criado_em > desde).exists()
            for t in (etiquetas, anotacoes, resolucoes, respostas, correcoes)
        ),
    )


async def _parados(
    conn: AsyncConnection, desde: float, limite: int, nomes: Sequence[str] | None = None
) -> list[str]:
    """Sem leitura nem novidade desde então. Vazio enquanto as leituras não forem contadas há esse
    tempo todo: antes disso, "ninguém abriu" quer dizer "ninguém contava" (D-301)."""
    e, b, v = entidades.c, brutos.c, limpos.c
    contando = await conn.scalar(select(func.min(tamanhos.c.dia)))
    if contando is None or contando > time.strftime("%Y-%m-%d", time.gmtime(desde - 3 * 3600)):
        return []
    dele = select(b.id).where(b.entidade == e.entidade).correlate(entidades)
    chaves = select(v.chave).where(v.entidade == e.entidade).correlate(entidades)
    q = (
        select(e.entidade)
        .where(
            e.entidade.not_in(select(guardados.c.entidade)),
            dele.exists(),
            ~dele.where(
                or_(b.ultimo_recebimento > desde, b.estado.not_in(estados.INCORPORADOS))
            ).exists(),
            # O caso aprovado de um parser e a chave liberada a um cliente dependem das linhas.
            ~select(referencias.c.id).where(referencias.c.bruto_id.in_(dele)).exists(),
            ~select(acessos.c.chave).where(acessos.c.chave.in_(chaves)).exists(),
            ~_em_uso(e.entidade, desde),
        )
        .limit(limite)
    )
    if nomes is not None:
        q = q.where(e.entidade.in_(nomes))
    return list(await conn.scalars(q))


# --- Ir e voltar -------------------------------------------------------------------------------


async def _linhas(conn: AsyncConnection, tabela: str, nome: str) -> list[dict[str, Any]]:
    """As linhas como estão no banco, sem passar pelos tipos do esquema."""
    q = text(f"SELECT * FROM {tabela} WHERE entidade = :e ORDER BY {TABELAS[tabela]}")  # noqa: S608
    return [
        {c: compactado.abrir(v) for c, v in r._mapping.items()}
        for r in await conn.execute(q, {"e": nome})
    ]


async def _empacotar(conn: AsyncConnection, nome: str) -> str | None:
    """Nada, se ele já está na auxiliar: o que resta aqui tomaria o lugar da cópia boa."""
    q = text("SELECT consolidado FROM entidades WHERE entidade = :e")
    crua = await conn.scalar(q, {"e": nome})
    if crua is None or compactado.e_marca(crua):
        return None
    ficha = compactado.abrir(crua)
    linhas = {t: await _linhas(conn, t, nome) for t in TABELAS}
    return json.dumps({"consolidado": ficha, **linhas}, ensure_ascii=False)


async def _guardar(db: Database, nomes: Sequence[str], desde: float) -> int:
    """Copia, confere e só então remove. O que mudou no meio fica no banco."""
    aux = db.auxiliar

    async def ler(conn: AsyncConnection) -> dict[str, str]:
        lidos = {n: await _empacotar(conn, n) for n in nomes}
        return {n: t for n, t in lidos.items() if t is not None}

    async def trocar(conn: AsyncConnection) -> int:
        feitos = 0
        for nome in await _parados(conn, desde, len(nomes), nomes):
            # O que está no banco agora contra o que a auxiliar devolve do disco.
            if nome in (aux.em_leitura or ()) or await _empacotar(conn, nome) != aux.texto(nome):
                continue
            await _remover(conn, nome)
            feitos += 1
        return feitos

    if not (pacotes := await db.num_passo(ler, fundo=True)):
        return 0
    indices = {n: textos.colunas(json.loads(t)) for n, t in pacotes.items()}
    await asyncio.to_thread(aux.guardar, pacotes, indices)
    feitos: int = await db.gravar_num_passo(trocar, fundo=True)
    return feitos


async def _remover(conn: AsyncConnection, nome: str) -> None:
    await textos.indexar(conn, nome, None, [])
    for tabela in reversed(TABELAS):
        await conn.execute(text(f"DELETE FROM {tabela} WHERE entidade = :e"), {"e": nome})  # noqa: S608
    await conn.execute(
        text("UPDATE entidades SET consolidado = :m WHERE entidade = :e"),
        {"m": compactado.marca(nome), "e": nome},
    )
    await conn.execute(insert(guardados).values(entidade=nome, desde=time.time()))


async def _destes(conn: AsyncConnection, nomes: Sequence[str]) -> list[str]:
    """Os que estão na auxiliar. Quem diz é o banco: se o arquivo sumiu, ler falha com o motivo, em
    vez de a ficha parecer vazia."""
    if not nomes or not _aux(conn).tem:
        return []
    g = guardados.c.entidade
    achados: list[str] = []
    for i in range(0, len(nomes), 500):
        achados += await conn.scalars(select(g).where(g.in_(nomes[i : i + 500])))
    return achados


def _aux(conn: AsyncConnection) -> Auxiliar:
    aux: Auxiliar = conn.info["auxiliar"]
    return aux


async def esta(conn: AsyncConnection, nome: str) -> bool:
    return bool(await _destes(conn, [nome]))


async def registros(conn: AsyncConnection, nome: str) -> list[dict[str, Any]]:
    """As capturas lidas de um processo guardado, para quem lê vários sem trazê-los de volta."""
    if not await esta(conn, nome):
        return []
    return ultimas(json.loads(_aux(conn).texto(nome)))


def ultimas(pacote: dict[str, Any]) -> list[dict[str, Any]]:
    """A última versão limpa de cada chave, com o que o bruto diz dela."""
    capturas = {b["id"]: b for b in pacote["brutos"]}
    por_chave: dict[str, dict[str, Any]] = {}
    for v in sorted(pacote["limpos"], key=lambda v: v["versao"]):
        por_chave[v["chave"]] = v
    saida = []
    for v in por_chave.values():
        b = capturas[v["bruto_id"]]
        quando = v["referencia_em"] or b["capturado_em"] or b["recebido_em"]
        dados = json.loads(v["dados"])
        saida.append({**v, "dados": dados, "publicado_em": quando, "historico": b["historico"]})
    return saida


async def desguardar(conn: AsyncConnection, nome: str) -> bool:
    """Põe tudo de volta no banco, como estava. Na mesma transação de quem precisa dele."""
    if not await esta(conn, nome):
        return False
    pacote = json.loads(_aux(conn).texto(nome))
    # Enquanto ele esteve fora, o banco pode ter dado a outro o número de uma linha dele.
    novo: dict[str, dict[int, int]] = {t: {} for t in TABELAS}
    for tabela in TABELAS:
        q = text(f"SELECT name FROM pragma_table_info('{tabela}')")  # noqa: S608
        existem = set(await conn.scalars(q))
        for guardada in pacote[tabela]:
            linha = {c: v for c, v in guardada.items() if c in existem}
            if tabela == "limpos":
                linha["bruto_id"] = novo["brutos"].get(linha["bruto_id"], linha["bruto_id"])
                linha["dados"] = compactado.compactar(linha["dados"])
            feito = await _repor(conn, tabela, linha)
            if "id" in guardada:
                novo[tabela][guardada["id"]] = feito
    for b in pacote["brutos"]:
        if (era := b["limpo_id"]) is not None and novo["limpos"].get(era, era) != era:
            certo = update(brutos).where(brutos.c.id == novo["brutos"][b["id"]])
            await conn.execute(certo.values(limpo_id=novo["limpos"][era]))
    await conn.execute(
        text("UPDATE entidades SET consolidado = :c WHERE entidade = :e"),
        {"c": pacote["consolidado"], "e": nome},
    )
    await textos.gravar_indice(conn, nome, textos.colunas(pacote))
    await conn.execute(delete(guardados).where(guardados.c.entidade == nome))
    return True


async def chegou(conn: AsyncConnection, nomes: Sequence[str]) -> None:
    """Captura nova ou pedido de processo guardado: ele volta antes. Com a auxiliar fora do ar, a
    captura entra do mesmo jeito e espera como pendência: receber não para nunca."""
    for nome in await _destes(conn, nomes):
        with contextlib.suppress(AuxiliarFora):
            await desguardar(conn, nome)


async def _repor(conn: AsyncConnection, tabela: str, linha: dict[str, Any]) -> int:
    q = text(f"SELECT 1 FROM {tabela} WHERE id = :i")  # noqa: S608
    if "id" in linha and await conn.scalar(q, {"i": linha["id"]}):
        del linha["id"]
    colunas, valores = ", ".join(linha), ", ".join(f":{c}" for c in linha)
    sql = f"INSERT INTO {tabela} ({colunas}) VALUES ({valores})"  # noqa: S608
    numero: int = (await conn.execute(text(sql), linha)).lastrowid
    return numero


async def conferir_arquivo(db: Database) -> None:
    """Ao subir: sem ninguém guardado, nada a fazer. O arquivo que sumiu volta da cópia."""
    async with db.leitura() as conn:
        db.auxiliar.tem = await conn.scalar(select(guardados.c.entidade).limit(1)) is not None
    if not db.auxiliar.tem or db.auxiliar.existe:
        return
    try:
        if await asyncio.to_thread(db.auxiliar.repor):
            log.warning("a base auxiliar tinha sumido: pus a cópia no lugar")
            return
        db.auxiliar.defeito = f"o arquivo {db.auxiliar.caminho} sumiu, e não há cópia"
    except (sqlite3.Error, OSError) as exc:
        db.auxiliar.defeito = f"o arquivo sumiu, e a cópia não serviu: {exc}"
    log.critical("base auxiliar: %s", db.auxiliar.defeito)


def trazer_todos(conn: Connection, settings: Settings) -> int:
    """Na volta a uma versão que não conhece a base auxiliar (migração 0039)."""
    aux = Auxiliar(settings.arquivo_auxiliar)
    conn.info["auxiliar"] = aux
    try:
        nomes = list(conn.scalars(select(guardados.c.entidade)))
        return sum(_direto(conn, partial(desguardar, nome=n)) for n in nomes)
    finally:
        del conn.info["auxiliar"]
        aux.close()


# --- A rotina do dia ---------------------------------------------------------------------------


async def _voltar(db: Database) -> int:
    """Quem passou a ser usado, ou acompanhado, depois de guardado."""
    g = guardados.c
    q = select(g.entidade).where(_em_uso(g.entidade, g.desde)).limit(LEVA)
    async with db.leitura() as conn:
        nomes = list(await conn.scalars(q))
    return await trazer(db, nomes)


async def trazer(db: Database, nomes: Sequence[str]) -> int:
    """Traz de volta os destes que estão guardados, para quem vai ler vários."""

    async def quais(conn: AsyncConnection) -> list[str]:
        return await _destes(conn, nomes)

    nomes = await db.num_passo(quais) if db.auxiliar.tem else []
    feitos = 0
    for i in range(0, len(nomes), LOTE):
        lote = nomes[i : i + LOTE]

        async def repor(conn: AsyncConnection, lote: Sequence[str] = lote) -> int:
            return sum([await desguardar(conn, n) for n in lote])

        feitos += await db.gravar_num_passo(repor, fundo=True)
    return feitos


async def trazer_guardados(db: Database) -> int:
    async with db.leitura() as conn:
        nomes = list(await conn.scalars(select(guardados.c.entidade)))
    return await trazer(db, nomes)


async def situacao(db: Database) -> dict[str, Any]:
    """Para quem cuida do servidor: confere tudo de novo e diz o motivo do defeito."""
    async with db.leitura() as conn:
        processos = await conn.scalar(select(func.count()).select_from(guardados)) or 0
    motivo = db.auxiliar.defeito
    if processos and not motivo:
        try:
            await _conferir(db)
            motivo = f"{db.auxiliar.faltam} sem cópia lá" if db.auxiliar.faltam else None
        except AuxiliarFora as exc:
            motivo = str(exc)
    return {"processos": processos, "bytes": db.auxiliar.situacao()["bytes"], "motivo": motivo}


async def _conferir(db: Database) -> None:
    """Todo guardado tem cópia na auxiliar?"""
    faltam, depois = 0, ""
    while True:
        g = guardados.c
        async with db.leitura() as conn:
            q = select(g.entidade).where(g.entidade > depois).order_by(g.entidade).limit(5_000)
            nomes = list(await conn.scalars(q))
        if not nomes:
            break
        faltam += len(await asyncio.to_thread(db.auxiliar.sem_copia, nomes))
        depois = nomes[-1]
    db.auxiliar.faltam = faltam


async def rodar(db: Database, agora: float) -> dict[str, int]:
    """Traz de volta quem passou a ser usado e guarda quem parou, uma leva por vez (D-303)."""
    feito = {"processos_guardados": 0, "processos_que_voltaram": 0}
    if db.auxiliar.caminho is not None:
        async with db.auxiliar.vez:  # a do dia e a do painel podem vir juntas
            db.auxiliar.em_leitura = set()
            try:
                await _rodar(db, agora, feito)
            except (AuxiliarFora, sqlite3.Error, OSError) as exc:  # o resto da manutenção segue
                db.auxiliar.defeito = str(exc)
                log.error("base auxiliar: %s", exc)
            finally:
                db.auxiliar.em_leitura = None
    return feito


async def _rodar(db: Database, agora: float, feito: dict[str, int]) -> None:
    dias = db.settings.auxiliar_dias
    if db.auxiliar.tem:
        feito["processos_que_voltaram"] = await _voltar(db)
    desde = agora - dias * DIA
    if dias:
        async with db.leitura() as conn:
            nomes = await _parados(conn, desde, LEVA)
            ultima = await conn.scalar(select(func.max(guardados.c.desde))) or 0
        if len(nomes) < LEVA and ultima > agora - A_CADA:
            nomes = []
        db.auxiliar.tem |= bool(nomes)
        for i in range(0, len(nomes), LOTE):
            feito["processos_guardados"] += await _guardar(db, nomes[i : i + LOTE], desde)
    if db.auxiliar.tem and db.auxiliar.existe:
        await asyncio.to_thread(db.auxiliar.indexar_atrasados, textos.colunas)
        await _conferir(db)
