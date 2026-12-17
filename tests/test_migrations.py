from __future__ import annotations

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext

from datalake.config import Settings
from datalake.db import current_revision, head_revision, make_sync_engine, migrate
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
                        not (tipo == "table" and str(nome).startswith("entidades_fts"))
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
