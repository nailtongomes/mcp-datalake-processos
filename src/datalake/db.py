"""Engine assíncrono, transações de escrita serializadas e migrations."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import ExceptionContext, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from . import compactado
from .auxiliar import Auxiliar
from .config import Settings

log = logging.getLogger(__name__)


def _sync_url(url: str) -> str:
    """URL síncrona equivalente (Alembic e CLI): ``sqlite+aiosqlite`` → ``sqlite``."""
    parsed = make_url(url)
    driver = parsed.drivername.split("+", 1)[0]
    return parsed.set(drivername=driver).render_as_string(hide_password=False)


ESPERA_SEGUNDOS = 5  # quanto uma escrita espera a outra soltar o banco
# FULL: o 202 vale mesmo com queda de energia (mesma escolha do mensageiro, D-64 de lá).
SINCRONIA = "FULL"
# O comando inteiro, na pasta deploy da instalação: quem lê isto está com o serviço parado.
COMO_VOLTAR = (
    "Rode `docker compose -f compose.producao.yaml run --rm datalake restaurar`: ele escolhe a "
    "última cópia boa e pergunta antes."
)


def _preparar_sqlite(settings: Settings, url: str) -> None:
    database = make_url(url).database
    if database and database != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)


def _pragmas(auxiliar: Auxiliar) -> Any:
    def on_connect(dbapi_conn: Any, _: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute(f"PRAGMA synchronous={SINCRONIA}")
        cur.execute(f"PRAGMA busy_timeout={ESPERA_SEGUNDOS * 1000}")
        cur.execute("PRAGMA foreign_keys=ON")
        # Uma carga grande deixa o arquivo do WAL com o tamanho do pico, para sempre.
        cur.execute(f"PRAGMA journal_size_limit={64 * 1024 * 1024}")
        cur.close()
        compactado.registrar(dbapi_conn, auxiliar.ficha)

    return on_connect


def make_sync_engine(settings: Settings, auxiliar: Auxiliar | None = None) -> Engine:
    url = _sync_url(settings.database_url)
    if settings.is_sqlite:
        _preparar_sqlite(settings, url)
    engine = create_engine(url)
    if settings.is_sqlite:
        auxiliar = auxiliar or Auxiliar(settings.arquivo_auxiliar)
        event.listen(engine, "connect", _pragmas(auxiliar))
    return engine


def disco_cheio(exc: BaseException) -> bool:
    """O banco recusou a gravação por falta de espaço (D-194)."""
    return isinstance(exc, DBAPIError) and "disk is full" in str(exc.orig)


def com_defeito(exc: BaseException | None) -> bool:
    """O arquivo do banco está estragado: só restaurar resolve (D-258)."""
    texto = str(getattr(exc, "orig", exc))
    return "disk image is malformed" in texto or "file is not a database" in texto


class FilaDeEscrita:
    """Um escritor por vez, e quem espera resposta passa na frente do trabalho de fundo (D-180).

    O worker pega um lote de capturas de uma vez. Por ordem de chegada, quem enviasse uma captura
    esperava o lote inteiro ser publicado. A cada ``VEZES`` da frente, uma do fundo entra: o fundo
    anda sempre, e quem está na frente espera no máximo uma publicação."""

    VEZES = 4

    def __init__(self) -> None:
        self._ocupada = False
        self._seguidas = 0
        self._frente: deque[asyncio.Future[None]] = deque()
        self._fundo: deque[asyncio.Future[None]] = deque()

    def _proximo(self) -> asyncio.Future[None] | None:
        while self._frente or self._fundo:
            vez_do_fundo = not self._frente or (self._fundo and self._seguidas >= self.VEZES)
            f = (self._fundo if vez_do_fundo else self._frente).popleft()
            if f.done():  # desistiu enquanto esperava
                continue
            self._seguidas = 0 if vez_do_fundo else self._seguidas + 1
            return f
        return None

    def _passar(self) -> None:
        f = self._proximo()
        self._ocupada = f is not None
        if f is not None:
            f.set_result(None)

    @asynccontextmanager
    async def vez(self, fundo: bool) -> AsyncIterator[None]:
        if self._ocupada:
            f = asyncio.get_running_loop().create_future()
            (self._fundo if fundo else self._frente).append(f)
            try:
                await f
            except asyncio.CancelledError:
                if f.done() and not f.cancelled():  # a vez já era dele: passa adiante
                    self._passar()
                raise
        self._ocupada = True
        try:
            yield
        finally:
            self._passar()


class FilaDeLeitura:
    """Uma leitura curta por vez; a demorada sai da fila e segue ao lado (D-198).

    Parece contra a intuição, mas o SQLite disputa a mesma trava de memória em cada pedaço de JSON
    que lê, e o Python tem a dele: oito leituras juntas entregavam 9 carteiras por segundo, e uma
    por vez entrega 190. A leitura que passa de ``CURTA`` libera a vez, para uma consulta pesada não
    segurar quem só abre uma ficha; no máximo ``LONGAS`` seguem assim ao mesmo tempo."""

    CURTA = 0.05  # segundos
    LONGAS = 3

    def __init__(self) -> None:
        self._vez = asyncio.Lock()
        self._longas = asyncio.Semaphore(self.LONGAS)
        self._threads = ThreadPoolExecutor(self.LONGAS + 1, thread_name_prefix="leitura")

    async def rodar[T](self, ler: Callable[[], T]) -> T:
        await self._vez.acquire()
        na_vez, longa = True, False
        try:
            futuro = asyncio.get_running_loop().run_in_executor(self._threads, ler)
            await asyncio.wait({futuro}, timeout=self.CURTA)
            if not futuro.done() and not self._longas.locked():
                longa = await self._longas.acquire()
                self._vez.release()
                na_vez = False
            return await futuro
        finally:
            if na_vez:
                self._vez.release()
            if longa:
                self._longas.release()

    def fechar(self) -> None:
        self._threads.shutdown(wait=False, cancel_futures=True)


class _Direta:
    """A conexão que ``num_passo`` entrega: a mesma interface, respondida na hora."""

    def __init__(self, conn: Connection) -> None:
        self._conn, self.info, self.dialect = conn, conn.info, conn.dialect

    async def execute(self, *a: Any, **k: Any) -> Any:
        return self._conn.execute(*a, **k)

    async def scalar(self, *a: Any, **k: Any) -> Any:
        return self._conn.scalar(*a, **k)

    async def scalars(self, *a: Any, **k: Any) -> Any:
        return self._conn.scalars(*a, **k)


def _direto[T](conn: Connection, passo: Callable[[AsyncConnection], Coroutine[Any, Any, T]]) -> T:
    """Roda ``passo`` do começo ao fim nesta thread. Ele só pode esperar pelo banco."""
    tarefa = passo(cast(AsyncConnection, _Direta(conn)))
    try:
        tarefa.send(None)
    except StopIteration as fim:
        return cast(T, fim.value)
    tarefa.close()
    raise RuntimeError("num_passo: a leitura esperou por algo que não é o banco")


class Database:
    """Acesso ao banco.

    Leituras usam conexões do pool à vontade (WAL). Escritas passam por ``escrita()``, que as
    serializa no processo: o SQLite tem um escritor por vez, e fila no asyncio é mais barata e
    mais justa que disputar o ``busy_timeout`` (D-03).
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.auxiliar = Auxiliar(settings.arquivo_auxiliar)
        self._info = {"arquivo_frio": settings.arquivo_frio, "auxiliar": self.auxiliar}
        if settings.is_sqlite:
            _preparar_sqlite(settings, settings.database_url)
        self.engine: AsyncEngine = create_async_engine(settings.database_url)
        if settings.is_sqlite:
            event.listen(self.engine.sync_engine, "connect", _pragmas(self.auxiliar))
        self.estragada = False  # uma leitura ou gravação achou defeito no arquivo do banco
        event.listen(self.engine.sync_engine, "handle_error", self._anotar)
        self._fila = FilaDeEscrita()
        self._direto: Engine | None = None
        self._leituras = FilaDeLeitura()
        self._escritor = ThreadPoolExecutor(1, thread_name_prefix="escrita")
        self._fundo = ThreadPoolExecutor(1, thread_name_prefix="fundo")

    def _anotar(self, contexto: ExceptionContext) -> None:
        if com_defeito(contexto.original_exception) and not self.estragada:
            self.estragada = True
            log.critical("a base está com defeito. Pare o serviço (`stop`). %s", COMO_VOLTAR)

    @asynccontextmanager
    async def escrita(self, *, fundo: bool = False) -> AsyncIterator[AsyncConnection]:
        """``fundo``: ninguém espera por esta resposta; quem espera passa na frente."""
        async with self._fila.vez(fundo), self.engine.begin() as conn:
            conn.info.update(self._info)
            yield conn

    @asynccontextmanager
    async def leitura(self) -> AsyncIterator[AsyncConnection]:
        async with self.engine.connect() as conn:
            conn.info.update(self._info)
            yield conn

    async def num_passo[T](
        self, ler: Callable[[AsyncConnection], Coroutine[Any, Any, T]], *, fundo: bool = False
    ) -> T:
        """Uma leitura de muitas consultas curtas numa ida só à thread do banco (D-190).

        Cada consulta por ``leitura()`` vai à thread e volta, e a cada volta espera a vez no laço:
        com o serviço ocupado, meia centena de consultas de 0,1 ms vira meio segundo. ``ler`` roda
        fora do laço: só pode esperar pelo banco e não pode mudar nada do serviço. ``fundo``: a
        leitura é da esteira: nem entra na fila de quem espera resposta, nem ocupa a thread que
        grava (D-208)."""
        if not self.settings.is_sqlite:
            async with self.leitura() as conn:
                return await ler(conn)

        motor = self._motor()  # aqui, e não nas threads: um motor só

        def rodar() -> T:
            with motor.connect() as conn:
                conn.info.update(self._info)
                # Um retrato só do começo ao fim: sem isto cada consulta via o banco de um instante,
                # e o processo que ia para a auxiliar no meio saía pela metade (D-303).
                conn.exec_driver_sql("BEGIN")
                return _direto(conn, ler)

        if fundo:
            return await asyncio.get_running_loop().run_in_executor(self._fundo, rodar)
        return await self._leituras.rodar(rodar)

    async def gravar_num_passo[T](
        self, gravar: Callable[[AsyncConnection], Coroutine[Any, Any, T]], *, fundo: bool = False
    ) -> T:
        """``escrita`` numa ida só à thread do banco, com as mesmas regras de ``num_passo``: tudo
        ou nada, e na mesma fila (D-200)."""
        if not self.settings.is_sqlite:
            async with self.escrita(fundo=fundo) as conn:
                return await gravar(conn)

        motor = self._motor()  # aqui, e não nas threads: um motor só

        def rodar() -> T:
            with motor.begin() as conn:
                conn.info.update(self._info)
                return _direto(conn, gravar)

        async with self._fila.vez(fundo):
            futuro = asyncio.get_running_loop().run_in_executor(self._escritor, rodar)
            try:
                return await asyncio.shield(futuro)
            except asyncio.CancelledError:
                await asyncio.wait({futuro})  # a vez só passa quando a gravação terminou
                raise

    def _motor(self) -> Engine:
        if self._direto is None:
            self._direto = make_sync_engine(self.settings, self.auxiliar)
            event.listen(self._direto, "handle_error", self._anotar)
        return self._direto

    async def close(self) -> None:
        await self.engine.dispose()
        self._leituras.fechar()
        self._escritor.shutdown(wait=False, cancel_futures=True)
        self._fundo.shutdown(wait=False, cancel_futures=True)
        if self._direto is not None:
            self._direto.dispose()
        self.auxiliar.close()


def alembic_config(settings: Settings) -> Any:
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.attributes["settings"] = settings
    return cfg


def migrate(
    settings: Settings,
    revision: str = "head",
    avulsa: Callable[[], int] | None = None,
    descer: bool = False,
) -> None:
    """Aplica as migrations (síncrono: chame antes de subir o loop ou via ``to_thread``).

    ``avulsa``: o arquivo é uma cópia que se joga fora se algo falhar (D-294). Sem diário nem espera
    pelo disco, e a função é chamada enquanto o SQLite trabalha. ``descer``: desfaz até a
    ``revision``, para a versão anterior abrir o banco (D-297)."""
    from alembic import command

    engine = make_sync_engine(settings)
    try:
        with engine.begin() as conn:
            if avulsa:
                conn.exec_driver_sql("PRAGMA journal_mode=OFF")
                conn.exec_driver_sql("PRAGMA synchronous=OFF")
                cast(Any, conn.connection.driver_connection).set_progress_handler(avulsa, 100_000)
            if settings.is_sqlite:
                # O driver grava cada CREATE e DROP na hora. Sem isto, cair no meio deixava a
                # migração pela metade, e o serviço não subia mais (D-225).
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            cfg = alembic_config(settings)
            cfg.attributes["connection"] = conn
            (command.downgrade if descer else command.upgrade)(cfg, revision)
            if settings.is_sqlite:
                # Tabela refeita perde as estatísticas, e sem elas o SQLite escolhe índice errado.
                conn.exec_driver_sql("PRAGMA optimize=0x10002")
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
