"""Manutenção: retenção do bruto (D-05), arquivo frio (D-68), poda de versões (D-69) e
prazo da trilha de eventos (D-66). Roda uma vez por dia no serviço e em ``datalake manutencao``.

Leveza sem perder o replay: o que já virou dado objetivo (limpo e ficha) sai do banco; o corpo
vai antes para o arquivo frio, se configurado. Pendente nunca perde o corpo: é a matéria-prima
do script que ainda vai ser escrito ou corrigido (e reprocessado sozinho quando entrar).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from sqlalchemy import delete, exists, func, select, update

from . import arquivo_frio, estados
from .conhecimento import EXTERNO
from .db import Database
from .eventos import podar as podar_eventos
from .schema import auditoria, brutos, conteudos, limpos

LOTE_ARQUIVO = 200


def _ainda_usado() -> Any:
    # Um corpo só sai quando nenhum bruto que ainda precisa dele o referencia (o mesmo
    # conteúdo pode estar numa chave já limpa e em outra pendente).
    return exists().where(
        brutos.c.hash_bruto == conteudos.c.hash, brutos.c.corpo_descartado_em.is_(None)
    )


async def _apagar_corpos(db: Database) -> tuple[int, int]:
    """Apaga os corpos sem uso; com arquivo frio, só depois de escritos lá (em lotes, sem
    segurar a escrita do banco enquanto grava os arquivos)."""
    base = db.settings.arquivo_frio
    if base is None:
        async with db.escrita(fundo=True) as conn:
            res = await conn.execute(delete(conteudos).where(~_ainda_usado()))
        return res.rowcount or 0, 0
    apagados = arquivados = 0
    while True:
        async with db.leitura() as conn:
            lote = list(
                await conn.execute(
                    select(conteudos.c.hash, conteudos.c.corpo, conteudos.c.compressao)
                    .where(~_ainda_usado())
                    .limit(LOTE_ARQUIVO)
                )
            )
        if not lote:
            return apagados, arquivados

        def escrever(linhas: list[Any] = lote, pasta: Path = Path(base)) -> None:
            for linha in linhas:
                arquivo_frio.guardar(pasta, linha.hash, linha.corpo, linha.compressao)

        await asyncio.to_thread(escrever)  # erro de disco interrompe sem apagar nada
        arquivados += len(lote)
        async with db.escrita(fundo=True) as conn:
            res = await conn.execute(
                delete(conteudos).where(
                    conteudos.c.hash.in_([linha.hash for linha in lote]), ~_ainda_usado()
                )
            )
            apagados += res.rowcount or 0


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
    async with db.escrita(fundo=True) as conn:
        res = await conn.execute(delete(limpos).where(limpos.c.id.in_(velhas)))
    return res.rowcount or 0


async def descartar_corpos(db: Database, agora: float | None = None) -> dict[str, Any]:
    agora = time.time() if agora is None else agora
    limite = agora - db.settings.retencao_bruto_seconds
    async with db.escrita(fundo=True) as conn:
        marcados = await conn.execute(
            update(brutos)
            .where(
                brutos.c.estado.in_(estados.INCORPORADOS),
                brutos.c.corpo_descartado_em.is_(None),
                brutos.c.processado_em < limite,
            )
            .values(corpo_descartado_em=agora)
        )
    apagados, arquivados = await _apagar_corpos(db)
    versoes = await podar_versoes(db)
    async with db.escrita(fundo=True) as conn:
        eventos = await podar_eventos(conn, agora - db.settings.retencao_eventos_dias * 86_400)
        resultado = {
            "brutos_marcados": marcados.rowcount or 0,
            "corpos_apagados": apagados,
            "corpos_arquivados": arquivados,
            "versoes_podadas": versoes,
            "eventos_apagados": eventos,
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


async def contar_corpos(db: Database) -> int:
    async with db.leitura() as conn:
        return int((await conn.execute(select(func.count()).select_from(conteudos))).scalar_one())
