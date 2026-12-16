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
            diff = compare_metadata(MigrationContext.configure(conn), metadata)
    finally:
        engine.dispose()
    assert diff == []


def test_migrate_idempotente(settings: Settings) -> None:
    migrate(settings)
    migrate(settings)
    assert current_revision(settings) == head_revision(settings)
