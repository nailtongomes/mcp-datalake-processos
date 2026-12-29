"""Manutenção: retenção do bruto (D-05), arquivo frio (D-68), poda de versões (D-69) e
prazo da trilha de eventos (D-66); o que está parado fica compactado (D-210) e depois vai para a
base auxiliar (D-303). Roda uma vez por dia no serviço e em ``datalake manutencao``.

Leveza sem perder o replay: o que já virou dado objetivo (limpo e ficha) sai do banco; o corpo
vai antes para o arquivo frio, se configurado. Pendente nunca perde o corpo: é a matéria-prima
do script que ainda vai ser escrito ou corrigido (e reprocessado sozinho quando entrar).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import time
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select, update

from . import arquivo_frio, estados, guardados, uso, volta
from .compactado import MINIMO
from .config import DIA, Settings
from .conhecimento import EXTERNO
from .db import ESPERA_SEGUNDOS, Database
from .schema import auditoria, brutos, conteudos, entidades, eventos, limpos

LOTE = 200  # linhas por gravação: entre uma e outra, quem espera resposta passa na frente
LEVA = 20_000  # chaves lidas de uma vez, para a lista não crescer com a base
LOTE_COMPACTAR = 200  # linhas por vez, e no máximo ``LOTE_BYTES`` de texto: uns 30 ms de escrita
LOTE_BYTES = 1024 * 1024
GRANDE = 1024**3  # acima disto, devolver o espaço com o serviço no ar faria a gravação falhar


class SemEspaco(RuntimeError):
    pass


def _ainda_usado() -> Any:
    # Um corpo só sai quando nenhum bruto que ainda precisa dele o referencia (o mesmo
    # conteúdo pode estar numa chave já limpa e em outra pendente).
    return exists().where(
        brutos.c.hash_bruto == conteudos.c.hash, brutos.c.corpo_descartado_em.is_(None)
    )


async def _em_lotes(
    db: Database,
    chave: Any,
    onde: Any,
    comando: Any,
    antes: Callable[[list[Any]], Awaitable[None]] | None = None,
    conferir: bool = True,
) -> int:
    """Executa ``comando`` em tudo o que atende a ``onde``, em gravações curtas (D-231). A condição
    é conferida de novo na hora de gravar, salvo se quem chama sabe que ela não volta atrás.
    ``antes`` recebe as chaves de cada lote."""
    feitas = 0
    while True:
        async with db.leitura() as conn:
            chaves = list(await conn.scalars(select(chave).where(onde).limit(LEVA)))
        for i in range(0, len(chaves), LOTE):
            lote = chaves[i : i + LOTE]
            if antes is not None:
                await antes(lote)
            async with db.escrita(fundo=True) as conn:
                res = await conn.execute(
                    comando.where(chave.in_(lote), *([onde] if conferir else []))
                )
            feitas += res.rowcount or 0
        if len(chaves) < LEVA:
            return feitas


async def _apagar_corpos(db: Database) -> tuple[int, int]:
    """Apaga os corpos sem uso; com arquivo frio, só depois de escritos lá."""
    base = db.settings.arquivo_frio
    arquivados = 0

    async def arquivar(lote: list[Any]) -> None:
        nonlocal arquivados
        async with db.leitura() as conn:
            linhas = list(
                await conn.execute(
                    select(conteudos.c.hash, conteudos.c.corpo, conteudos.c.compressao).where(
                        conteudos.c.hash.in_(lote)
                    )
                )
            )

        def escrever() -> None:
            for linha in linhas:
                arquivo_frio.guardar(Path(str(base)), linha.hash, linha.corpo, linha.compressao)

        await asyncio.to_thread(escrever)  # erro de disco interrompe sem apagar o lote
        arquivados += len(linhas)

    apagados = await _em_lotes(
        db,
        conteudos.c.hash,
        ~_ainda_usado(),
        delete(conteudos),
        arquivar if base is not None else None,
    )
    return apagados, arquivados


async def _guardar_eventos(db: Database, lote: list[Any]) -> None:
    """A trilha que passou do prazo vai para a base auxiliar: nada se apaga por idade (D-305)."""
    async with db.leitura() as conn:
        linhas = await conn.execute(select(eventos).where(eventos.c.id.in_(lote)))
        velhos = [dict(r._mapping) for r in linhas]
    await asyncio.to_thread(db.auxiliar.guardar_eventos, velhos)


async def podar_versoes(db: Database) -> int:
    """Mantém as N versões limpas mais novas de cada chave (D-69). A versão atual nunca sai;
    a de classificação externa também não (não há corpo para refazê-la). Sem arquivo frio,
    não poda: a reanálise precisaria do corpo das capturas que as versões velhas guardam."""
    manter = db.settings.versoes_por_chave
    if manter <= 0 or db.settings.arquivo_frio is None:
        return 0
    ordem = (
        func.row_number()
        .over(partition_by=limpos.c.chave, order_by=limpos.c.versao.desc())
        .label("ordem")
    )
    numeradas = select(limpos.c.id, limpos.c.bruto_id, ordem).subquery()
    externas = select(brutos.c.id).where(brutos.c.script.startswith(EXTERNO))
    velhas = select(numeradas.c.id).where(
        numeradas.c.ordem > manter, numeradas.c.bruto_id.not_in(externas)
    )
    # Versão velha não volta a ser nova: conferir de novo leria a tabela inteira a cada lote.
    onde = limpos.c.id.in_(velhas)
    return await _em_lotes(db, limpos.c.id, onde, delete(limpos), conferir=False)


async def _compactar(db: Database, coluna: Any, chave: Any, *onde: Any) -> int:
    """Compacta a coluna nas linhas que ainda estão em texto, em lotes pequenos. A conta é feita
    pelo SQLite dentro do UPDATE: não há como gravar por cima do que mudou no meio."""
    ultimo: Any = None
    feitas = 0
    while True:
        q = select(chave, func.length(coluna)).where(
            func.typeof(coluna) == "text", func.length(coluna) >= MINIMO, *onde
        )
        if ultimo is not None:
            q = q.where(chave > ultimo)
        async with db.leitura() as conn:
            linhas = (await conn.execute(q.order_by(chave).limit(LOTE_COMPACTAR))).all()
        if not linhas:
            return feitas
        lote: list[Any] = []
        soma = 0
        for valor, tamanho in linhas:
            if lote and soma + tamanho > LOTE_BYTES:
                break
            lote.append(valor)
            soma += tamanho
        async with db.escrita(fundo=True) as conn:
            res = await conn.execute(
                update(coluna.table)
                .where(chave.in_(lote), func.typeof(coluna) == "text", *onde)
                .values({coluna: func.compactar(coluna)})
            )
        feitas += res.rowcount or 0
        ultimo = lote[-1]


async def compactar(db: Database, agora: float | None = None) -> dict[str, int]:
    """O que está em texto e já pode ficar compactado (D-210): todo dado extraído de captura (o
    novo já nasce assim) e a ficha que não muda há ``compactar_fichas_dias``."""
    if not db.settings.is_sqlite:
        return {"dados_compactados": 0, "fichas_compactadas": 0}
    dias = db.settings.compactar_fichas_dias
    limite = (time.time() if agora is None else agora) - dias * DIA
    parada = func.coalesce(entidades.c.mudou_em, entidades.c.atualizado_em) < limite
    return {
        "dados_compactados": await _compactar(db, limpos.c.dados, limpos.c.id),
        "fichas_compactadas": await _compactar(
            db, entidades.c.consolidado, entidades.c.entidade, parada
        )
        if dias > 0
        else 0,
    }


def devolver_espaco(settings: Settings, parado: bool = False) -> dict[str, Any]:
    """``VACUUM``: o SQLite reaproveita o espaço que sobra, mas não encolhe o arquivo sozinho.
    Com o serviço no ar, quem lê não percebe e quem grava espera; por isso há um teto."""
    banco = settings.arquivo_banco
    if banco is None or not banco.is_file():
        raise SemEspaco("só para SQLite em arquivo")
    inicio = time.time()
    conn = sqlite3.connect(banco, timeout=ESPERA_SEGUNDOS, isolation_level=None)
    try:
        paginas, livres, bytes_ = (
            conn.execute(f"PRAGMA {p}").fetchone()[0]
            for p in ("page_count", "freelist_count", "page_size")
        )
        antes, depois = paginas * bytes_, (paginas - livres) * bytes_
        if depois > GRANDE and not parado:
            raise SemEspaco(
                f"o banco tem {depois / 1e9:.1f} GB: pare o serviço e rode de novo com --parado"
            )
        # O SQLite monta o banco novo ao lado e depois passa pelo WAL: duas vezes o tamanho final.
        falta = 2.2 * depois - shutil.disk_usage(banco.parent).free
        if falta > 0:
            raise SemEspaco(f"faltam {falta / 1e6:.0f} MB livres em disco")
        os.environ["SQLITE_TMPDIR"] = str(banco.resolve().parent)  # /tmp pode ser pequeno
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        depois = conn.execute("PRAGMA page_count").fetchone()[0] * bytes_
    finally:
        conn.close()
    return {"antes": antes, "depois": depois, "segundos": round(time.time() - inicio, 1)}


async def descartar_corpos(db: Database, agora: float | None = None) -> dict[str, Any]:
    agora = time.time() if agora is None else agora
    limite = agora - db.settings.retencao_bruto_seconds
    vencidos = and_(
        brutos.c.estado.in_(estados.INCORPORADOS),
        brutos.c.corpo_descartado_em.is_(None),
        brutos.c.processado_em < limite,
        # O descarte se desfaz por 30 dias (D-275): até lá o conteúdo fica.
        or_(
            brutos.c.estado != estados.DESCARTADO,
            brutos.c.processado_em < agora - volta.PRAZO,
        ),
    )
    marcar = update(brutos).values(corpo_descartado_em=agora)
    marcados = await _em_lotes(db, brutos.c.id, vencidos, marcar)
    fora = await guardados.rodar(db, agora)  # antes: o corpo que era só deles sai também
    apagados, arquivados = await _apagar_corpos(db)
    versoes = await podar_versoes(db)
    compactados = await compactar(db, agora)
    antigos = eventos.c.quando < agora - db.settings.retencao_eventos_dias * DIA
    podados = await _em_lotes(
        db,
        eventos.c.id,
        antigos,
        delete(eventos),
        partial(_guardar_eventos, db) if db.auxiliar.caminho else None,
    )
    async with db.escrita(fundo=True) as conn:
        await uso.podar(conn, db.settings.retencao_eventos_dias)
        await volta.podar(conn, agora)
        resultado = {
            "brutos_marcados": marcados,
            "corpos_apagados": apagados,
            "corpos_arquivados": arquivados,
            "versoes_podadas": versoes,
            **compactados,
            **fora,
            "eventos_arquivados": podados,
        }
        if any(resultado.values()):
            await conn.execute(
                auditoria.insert().values(
                    quando=agora, quem="sistema", acao="retencao", detalhes=resultado
                )
            )
        if conn.dialect.name == "sqlite":
            # Estatísticas do planejador em dia: o SELECT livre (D-75) depende delas (D-77).
            await conn.exec_driver_sql("PRAGMA optimize")
    return resultado
