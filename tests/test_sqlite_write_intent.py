"""SQLite: a transaction that reads first and writes later fails *at once* with
"database is locked" when another connection committed in between (WAL can't
upgrade a stale snapshot; busy_timeout is not consulted). Work that intends to
write starts with BEGIN IMMEDIATE instead and simply waits for the lock."""

import asyncio

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine

from grunt.db import write_intent


def test_begin_statement_follows_intent(monkeypatch):
    monkeypatch.setattr(write_intent, "_process_default", False)
    assert write_intent.begin_statement() == "BEGIN"
    write_intent.set_write_intent(True)
    assert write_intent.begin_statement() == "BEGIN IMMEDIATE"
    write_intent.set_write_intent(False)
    monkeypatch.setattr(write_intent, "_process_default", True)
    assert write_intent.begin_statement() == "BEGIN"  # explicit intent wins


def test_process_default_applies_without_explicit_intent(monkeypatch):
    import contextvars

    monkeypatch.setattr(write_intent, "_process_default", True)
    fresh = contextvars.Context()
    assert fresh.run(write_intent.begin_statement) == "BEGIN IMMEDIATE"


def test_write_intent_context_restores_previous(monkeypatch):
    import contextvars

    monkeypatch.setattr(write_intent, "_process_default", False)

    def run():
        with write_intent.write_intent():
            assert write_intent.begin_statement() == "BEGIN IMMEDIATE"
        return write_intent.begin_statement()

    assert contextvars.Context().run(run) == "BEGIN"


def _engine(path):
    eng = create_async_engine(f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 5})

    @event.listens_for(eng.sync_engine, "connect")
    def _connect(dbapi_conn, _):
        dbapi_conn.isolation_level = None
        dbapi_conn.execute("PRAGMA journal_mode=WAL")

    @event.listens_for(eng.sync_engine, "begin")
    def _begin(conn):
        conn.exec_driver_sql(write_intent.begin_statement())

    return eng


async def _read_then_write(eng, other, intent: bool):
    write_intent.set_write_intent(intent)
    async with eng.connect() as a:
        await a.execute(text("select n from t"))  # starts the transaction
        if not intent:
            # Another process commits while we hold a (deferred) read snapshot.
            async with other.connect() as b:
                await b.execute(text("update t set n = n + 1"))
                await b.commit()
        await a.execute(text("update t set n = n + 10"))
        await a.commit()


@pytest.mark.asyncio
async def test_deferred_read_then_write_fails_immediately(tmp_path):
    eng = _engine(tmp_path / "db.sqlite")
    other = _engine(tmp_path / "db.sqlite")
    async with eng.begin() as c:
        await c.execute(text("create table t (n int)"))
        await c.execute(text("insert into t values (0)"))
    with pytest.raises(OperationalError, match="locked"):
        await _read_then_write(eng, other, intent=False)
    await eng.dispose()
    await other.dispose()


@pytest.mark.asyncio
async def test_immediate_writer_makes_the_other_wait(tmp_path):
    eng = _engine(tmp_path / "db.sqlite")
    other = _engine(tmp_path / "db.sqlite")
    async with eng.begin() as c:
        await c.execute(text("create table t (n int)"))
        await c.execute(text("insert into t values (0)"))

    async def competing_writer():
        write_intent.set_write_intent(True)
        await asyncio.sleep(0.05)  # starts while the first one holds the lock
        async with other.connect() as b:
            await b.execute(text("update t set n = n + 1"))
            await b.commit()

    async def first():
        write_intent.set_write_intent(True)
        async with eng.connect() as a:
            await a.execute(text("select n from t"))
            await asyncio.sleep(0.2)
            await a.execute(text("update t set n = n + 10"))
            await a.commit()

    await asyncio.gather(first(), competing_writer())
    async with eng.connect() as c:
        assert (await c.execute(text("select n from t"))).scalar() == 11
    await eng.dispose()
    await other.dispose()


@pytest.mark.asyncio
async def test_only_a_write_lock_holder_sees_the_latest_commit(tmp_path):
    """The document cache trusts a SQLite snapshot only under BEGIN IMMEDIATE."""
    from grunt.db.dialects import SqliteDialect

    dialect = SqliteDialect()
    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    dialect.setup_engine(eng)
    try:
        for intent in (True, False):
            write_intent.set_write_intent(intent)
            async with eng.connect() as conn:
                await conn.execute(text("select 1"))
                assert await conn.run_sync(dialect.sees_latest_commit) is intent
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_a_savepoint_that_opens_the_transaction_is_rolled_back_with_it(tmp_path):
    """A SAVEPOINT as the transaction's first statement must not start (and its
    RELEASE commit) a transaction of its own: the outer rollback takes it back."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from grunt.db.dialects import SqliteDialect

    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    SqliteDialect().setup_engine(eng)
    try:
        async with eng.begin() as conn:
            await conn.execute(text("create table t (n int)"))
        async with AsyncSession(eng) as session:
            async with session.begin_nested():
                await session.execute(text("insert into t values (1)"))
            await session.rollback()
        async with eng.connect() as conn:
            assert (await conn.execute(text("select count(*) from t"))).scalar() == 0
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_an_autocommit_connection_opens_no_transaction(tmp_path):
    """VACUUM runs on an AUTOCOMMIT connection - "cannot VACUUM from within a
    transaction" if the explicit BEGIN came anyway."""
    from grunt.db.dialects import SqliteDialect

    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    SqliteDialect().setup_engine(eng)
    try:
        for intent in (True, False):
            write_intent.set_write_intent(intent)
            async with eng.connect() as conn:
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.exec_driver_sql("VACUUM")
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_a_request_leaves_the_callers_write_intent_as_it_was(client):
    """Whoever awaits the app in its own task (the tests' ASGI client) keeps its
    own mark - not the last writing request's BEGIN IMMEDIATE."""
    write_intent.set_write_intent(False)
    await client.post("/api/v1/method/grunt.auth.user_api.refresh_api")
    assert write_intent.begin_statement() == "BEGIN"


@pytest.mark.asyncio
async def test_a_connection_opened_while_another_writes_is_set_up_at_once(tmp_path):
    """Connect-time settings must not wait for the write lock (it took the whole
    busy timeout) - nor, failing, skip the rest: Unicode lower() above all."""
    import time

    from grunt.db.dialects import SqliteDialect

    eng = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}", connect_args={"timeout": 5}
    )
    SqliteDialect().setup_engine(eng)
    try:
        async with eng.begin() as conn:
            await conn.execute(text("create table t (n int)"))
            # Never analysed: the connect-time optimize has work to do.
            await conn.execute(text("create index t_n on t (n)"))
            await conn.execute(text("insert into t values (1)"))
        async with eng.connect() as conn:
            vacuum = await conn.exec_driver_sql("PRAGMA auto_vacuum")
            assert vacuum.scalar() == 2  # a new database still gets it
        await eng.dispose()

        write_intent.set_write_intent(True)
        async with eng.connect() as writer:
            await writer.execute(text("insert into t values (1)"))  # holds the lock
            write_intent.set_write_intent(False)
            started = time.monotonic()
            async with eng.connect() as reader:
                assert (await reader.execute(text("select lower('ЇЖАК')"))).scalar() == "їжак"
                busy = await reader.exec_driver_sql("PRAGMA busy_timeout")
                assert busy.scalar() == 5000  # restored after optimize
            assert time.monotonic() - started < 2
    finally:
        await eng.dispose()
