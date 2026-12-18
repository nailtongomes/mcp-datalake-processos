"""Montagem do serviço: banco, biblioteca, executor e pipeline."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from sqlalchemy import insert, select

from .biblioteca import Biblioteca, BibliotecaInvalida, carregar
from .config import Settings
from .conhecimento import reconsolidar
from .consulta_sql import ConsultaSql
from .db import Database, migrate
from .executor import Executor
from .pedidos import Sinal
from .pipeline import Pipeline
from .schema import auditoria, scripts

log = logging.getLogger(__name__)


async def registrar_scripts(db: Database, bib: Biblioteca) -> list[str]:
    """Guarda um retrato de cada versão nova (D-08).

    A mesma ``VERSAO`` com código diferente é recusada: o registro limpo diz qual script e
    versão o gerou, e essa informação só vale se a versão não mudar de significado depois.
    """
    novos: list[str] = []
    async with db.escrita() as conn:
        existentes = {
            (linha.nome, linha.versao): linha.sha
            for linha in (
                await conn.execute(select(scripts.c.nome, scripts.c.versao, scripts.c.sha))
            ).all()
        }
        agora = time.time()
        for s in bib.scripts.values():
            sha = existentes.get((s.nome, s.versao))
            if sha is None:
                await conn.execute(
                    insert(scripts).values(
                        nome=s.nome,
                        versao=s.versao,
                        sha=s.sha,
                        tipo=s.tipo,
                        pacote=s.pacote,
                        codigo=s.codigo,
                        registrado_em=agora,
                    )
                )
                novos.append(f"{s.nome}@{s.versao}")
            elif sha != s.sha:
                raise BibliotecaInvalida(
                    f"script {s.nome}: o código mudou e VERSAO continua {s.versao}; "
                    "aumente VERSAO para publicar a mudança"
                )
        if novos:
            await conn.execute(
                insert(auditoria).values(
                    quando=agora, quem="sistema", acao="scripts_registrados", detalhes=novos
                )
            )
    return novos


class Servicos:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings)
        self.biblioteca = Biblioteca()
        self.executor = Executor(settings.executor_processos, settings.script_timeout_seconds)
        self.pipeline = Pipeline(self.db, self.biblioteca, self.executor)
        self.sinal_pedidos = Sinal()  # acorda workers em espera longa (D-35)
        self.consulta_sql = ConsultaSql(
            settings.arquivo_banco,
            settings.consulta_sql_linhas,
            settings.consulta_sql_segundos,
            settings.consulta_sql_por_dia,
        )

    async def iniciar(self) -> dict[str, Any]:
        if self.settings.auto_migrate:
            await asyncio.to_thread(migrate, self.settings)
        return await self.recarregar_biblioteca()

    async def recarregar_biblioteca(self) -> dict[str, Any]:
        bib = await asyncio.to_thread(carregar, self.settings.pacotes, self.settings.pacote_local)
        novos = await registrar_scripts(self.db, bib)
        self.biblioteca = bib
        self.pipeline.biblioteca = bib
        recuperados = await self.pipeline.recuperar()
        # Script novo: os pendentes voltam para a fila sozinhos (passo 7 da esteira, D-14).
        reprocessados = await self.pipeline.reprocessar_pendentes() if novos else 0
        if novos:
            log.info("scripts novos: %s; %d pendentes de volta à fila", novos, reprocessados)
        # Regras da visão consolidada mudaram (x-entidade, prioridade): recalcula (D-20).
        reconsolidadas = await reconsolidar(self.db, bib)
        return {
            "reconsolidadas": reconsolidadas,
            "scripts_novos": novos,
            "reprocessados": reprocessados,
            "recuperados": recuperados,
            "tipos": sorted(bib.schemas),
            "scripts": sorted(bib.scripts),
        }

    async def fechar(self) -> None:
        self.executor.fechar()
        await self.db.close()
