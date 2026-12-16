"""Retenção do bruto (D-05): depois de incorporado, fica a referência (hash e trecho)."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import delete, exists, select, update

from . import estados
from .db import Database
from .schema import auditoria, brutos, conteudos


async def descartar_corpos(db: Database, agora: float | None = None) -> dict[str, Any]:
    agora = time.time() if agora is None else agora
    limite = agora - db.settings.retencao_bruto_seconds
    async with db.escrita() as conn:
        marcados = await conn.execute(
            update(brutos)
            .where(
                brutos.c.estado.in_(estados.INCORPORADOS),
                brutos.c.corpo_descartado_em.is_(None),
                brutos.c.processado_em < limite,
            )
            .values(corpo_descartado_em=agora)
        )
        # Um corpo só sai quando nenhum bruto que ainda precisa dele o referencia (o mesmo
        # conteúdo pode estar numa chave já limpa e em outra pendente).
        ainda_usado = exists().where(
            brutos.c.hash_bruto == conteudos.c.hash, brutos.c.corpo_descartado_em.is_(None)
        )
        apagados = await conn.execute(delete(conteudos).where(~ainda_usado))
        resultado = {
            "brutos_marcados": marcados.rowcount or 0,
            "corpos_apagados": apagados.rowcount or 0,
        }
        if resultado["brutos_marcados"] or resultado["corpos_apagados"]:
            await conn.execute(
                auditoria.insert().values(
                    quando=agora, quem="sistema", acao="retencao", detalhes=resultado
                )
            )
    return resultado


async def contar_corpos(db: Database) -> int:
    from sqlalchemy import func

    async with db.leitura() as conn:
        return int((await conn.execute(select(func.count()).select_from(conteudos))).scalar_one())
