from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text

from datalake.config import Settings
from datalake.db import (
    alembic_config,
    current_revision,
    head_revision,
    make_sync_engine,
    migrate,
)
from datalake.schema import metadata


def test_schema_matches_migrations(settings: Settings) -> None:
    migrate(settings)
    assert current_revision(settings) == head_revision(settings)
    engine = make_sync_engine(settings)
    try:
        with engine.connect() as conn:
            # O índice de texto (FTS5, D-47) vive fora do metadata: tabela virtual e sombras.
            contexto = MigrationContext.configure(
                conn,
                opts={
                    "include_name": lambda nome, tipo, _: (
                        not (
                            tipo == "table"
                            and str(nome).startswith(("entidades_fts", "textos_fts"))
                        )
                    )
                },
            )
            diff = compare_metadata(contexto, metadata)
    finally:
        engine.dispose()
    assert diff == []


def test_migrate_idempotente(settings: Settings) -> None:
    migrate(settings)
    migrate(settings)
    assert current_revision(settings) == head_revision(settings)


def test_0016_guarda_as_vigias_e_volta(settings: Settings) -> None:
    """A tabela das vigias é refeita: nenhuma pode sumir, nem na ida nem na volta."""
    migrate(settings)
    cfg = alembic_config(settings)
    command.downgrade(cfg, "0015")
    engine = make_sync_engine(settings)
    colunas = "id, alvo, por, valor, etiqueta, dias, desde, buscas, autor, criado_em"
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO vigias ({colunas}) VALUES (7, 'oab:rn1234', 'oab', 'RN1234', "
                    "'carteira_x', 2, '2026-01-01', '{\"djen\": {\"em\": 5}}', 'token:x', 10.0)"
                )
            )
            antes = conn.execute(text(f"SELECT {colunas} FROM vigias")).all()
        migrate(settings)
        with engine.begin() as conn:
            assert conn.execute(text(f"SELECT {colunas} FROM vigias")).all() == antes
            novas = conn.execute(text("SELECT cliente, estado, teto, trazidos FROM vigias")).one()
            assert tuple(novas) == ("", "ativa", None, 0)
            dela = f"INSERT INTO vigias ({colunas}, cliente, estado, trazidos, mudou_em) "
            dela += f"SELECT 8, {colunas[4:]}, 'a', 'ativa', 0, 1.0 FROM vigias"
            conn.execute(text(dela))  # a mesma OAB, agora também de um cliente
        command.downgrade(cfg, "0015")
        with engine.begin() as conn:
            assert conn.execute(text(f"SELECT {colunas} FROM vigias")).all() == antes
    finally:
        engine.dispose()
