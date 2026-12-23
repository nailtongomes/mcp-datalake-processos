"""Ambiente Alembic: usa a conexão fornecida por ``datalake.db.migrate``."""

from __future__ import annotations

from alembic import context

from datalake.config import get_settings
from datalake.db import make_sync_engine
from datalake.schema import metadata

config = context.config
target_metadata = metadata


def _incluir(nome: str | None, tipo: str, _: object) -> bool:
    """O índice de texto (FTS5, migration 0001) fica fora do autogenerate."""
    return not (tipo == "table" and str(nome).startswith(("entidades_fts", "textos_fts")))


def run() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            include_name=_incluir,
        )
        with context.begin_transaction():
            context.run_migrations()
        return
    settings = config.attributes.get("settings") or get_settings()
    engine = make_sync_engine(settings)
    with engine.connect() as conn:
        context.configure(
            connection=conn,
            target_metadata=target_metadata,
            render_as_batch=True,
            include_name=_incluir,
        )
        with context.begin_transaction():
            context.run_migrations()
        conn.commit()


run()
