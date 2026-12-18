"""Engine assíncrono, transações de escrita serializadas e migrations."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from .config import Settings

log = logging.getLogger(__name__)


def _sync_url(url: str) -> str:
    """URL síncrona equivalente (Alembic e CLI): ``sqlite+aiosqlite`` → ``sqlite``."""
    parsed = make_url(url)
    driver = parsed.drivername.split("+", 1)[0]
    return parsed.set(drivername=driver).render_as_string(hide_password=False)


def _preparar_sqlite(settings: Settings, url: str) -> None:
    database = make_url(url).database
    if database and database != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)


def _pragmas(settings: Settings) -> Any:
    def on_connect(dbapi_conn: Any, _: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute(f"PRAGMA synchronous={settings.sqlite_synchronous}")
        cur.execute(f"PRAGMA busy_timeout={int(settings.sqlite_busy_timeout_ms)}")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return on_connect


def make_sync_engine(settings: Settings) -> Engine:
    url = _sync_url(settings.database_url)
    if settings.is_sqlite:
        _preparar_sqlite(settings, url)
    engine = create_engine(url)
    if settings.is_sqlite:
        event.listen(engine, "connect", _pragmas(settings))
    return engine


class Database:
    """Acesso ao banco.

    Leituras usam conexões do pool à vontade (WAL). Escritas passam por ``escrita()``, que as
    serializa no processo: o SQLite tem um escritor por vez, e fila no asyncio é mais barata e
    mais justa que disputar o ``busy_timeout`` (D-03).
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        if settings.is_sqlite:
            _preparar_sqlite(settings, settings.database_url)
        self.engine: AsyncEngine = create_async_engine(settings.database_url)
        if settings.is_sqlite:
            event.listen(self.engine.sync_engine, "connect", _pragmas(settings))
        self._lock_escrita = asyncio.Lock()

    @asynccontextmanager
    async def escrita(self) -> AsyncIterator[AsyncConnection]:
        async with self._lock_escrita, self.engine.begin() as conn:
            conn.info["arquivo_frio"] = self.settings.arquivo_frio
            yield conn

    @asynccontextmanager
    async def leitura(self) -> AsyncIterator[AsyncConnection]:
        async with self.engine.connect() as conn:
            conn.info["arquivo_frio"] = self.settings.arquivo_frio
            yield conn

    async def close(self) -> None:
        await self.engine.dispose()


def alembic_config(settings: Settings) -> Any:
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.attributes["settings"] = settings
    return cfg


def migrate(settings: Settings, revision: str = "head") -> None:
    """Aplica as migrations (síncrono: chame antes de subir o loop ou via ``to_thread``)."""
    from alembic import command

    engine = make_sync_engine(settings)
    try:
        with engine.begin() as conn:
            cfg = alembic_config(settings)
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, revision)
    finally:
        engine.dispose()


def current_revision(settings: Settings) -> str | None:
    from alembic.runtime.migration import MigrationContext

    engine = make_sync_engine(settings)
    try:
        with engine.connect() as conn:
            rev: str | None = MigrationContext.configure(conn).get_current_revision()
            return rev
    finally:
        engine.dispose()


def head_revision(settings: Settings) -> str | None:
    from alembic.script import ScriptDirectory

    head: str | None = ScriptDirectory.from_config(alembic_config(settings)).get_current_head()
    return head


def inserir(conn: AsyncConnection | Any, tabela: Any) -> Any:
    """``INSERT`` com ``on_conflict_do_update/nothing`` do dialeto da conexão.

    A base é SQLite (D-02), mas o upsert não precisa prender o código a ele: SQLite e
    PostgreSQL têm a mesma API no SQLAlchemy. O resto do acoplamento (FTS5, ``json_extract``)
    está descrito em D-68."""
    if conn.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert(tabela)
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    return sqlite_insert(tabela)
