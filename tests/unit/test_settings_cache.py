"""Cached document reads (grunt.db.cached): ``Cls.get_cached``,
``grunt.db.get_cached_doc`` / ``get_cached_value`` / ``get_single_value``."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import StaticPool

from grunt.db import cached
from grunt.site.doctypes.SystemSettings.system_settings import SystemSettings


async def _loads(monkeypatch) -> list[str]:
    """The DocTypes read past the cache from now on."""
    seen: list[str] = []
    load = cached.store_for

    def counting(dt, session):
        seen.append(dt.name)
        return load(dt, session)

    monkeypatch.setattr(cached, "store_for", counting)
    return seen


@pytest.mark.asyncio
async def test_read_once_then_from_the_cache(ctx, monkeypatch):
    loads = await _loads(monkeypatch)
    s = await SystemSettings.get_cached()
    assert isinstance(s, SystemSettings) and s.password_min_length == 1
    assert await ctx.db.get_single_value("SystemSettings", "password_min_length") == 1
    assert (await ctx.db.get_cached_doc("SystemSettings")).password_min_length == 1
    assert loads == ["SystemSettings"]


@pytest.mark.asyncio
async def test_a_save_drops_it(ctx):
    assert await ctx.db.get_single_value("SystemSettings", "password_min_length") == 1
    await ctx.save_doc("SystemSettings", "SystemSettings", {"password_min_length": 12})
    assert (await SystemSettings.get_cached()).password_min_length == 12  # own transaction
    await ctx.db._session().commit()
    assert (await SystemSettings.get_cached()).password_min_length == 12


@pytest.mark.asyncio
async def test_a_raw_db_write_drops_it(ctx):
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") is None
    await ctx.db.set_value("SystemSettings", "SystemSettings", "report_timeout", 30)
    await ctx.db._session().commit()
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") == 30


def _one_connection() -> bool:
    """SQLite in memory: every session shares one connection - and its transaction."""
    from conftest import test_engine

    return isinstance(test_engine.pool, StaticPool)


def _dialect() -> str:
    from conftest import test_engine

    return test_engine.dialect.name


separate_sessions = pytest.mark.skipif(
    _one_connection(), reason="needs a database with a connection per session"
)


async def _read_elsewhere(ctx, fieldname: str):
    """*fieldname* of SystemSettings as another request reads it - its own session."""
    engine = ctx.get_engine()
    async with AsyncSession(engine) as other, ctx.system_context(other, engine):
        return await ctx.db.get_single_value("SystemSettings", fieldname)


@separate_sessions
@pytest.mark.asyncio
async def test_an_uncommitted_write_is_not_cached_for_others(ctx):
    await ctx.db.set_value("SystemSettings", "SystemSettings", "report_timeout", 30)
    # The writer sees its own write, past the cache...
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") == 30
    # ...another request the committed value, before and after the writer's reads.
    assert await _read_elsewhere(ctx, "report_timeout") is None
    await ctx.db._session().rollback()
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") is None
    assert await _read_elsewhere(ctx, "report_timeout") is None


@separate_sessions
@pytest.mark.asyncio
async def test_forgetting_the_whole_site_counts_as_a_write(ctx):
    meta = await ctx.get_meta("SystemSettings")
    await ctx.db._session().execute(meta.table.update().values(report_timeout=30))
    cached.forget_cached()  # raw SQL: the caller says what it touched
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") == 30
    assert await _read_elsewhere(ctx, "report_timeout") is None
    await ctx.db._session().rollback()
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") is None


def _load_sessions(monkeypatch) -> list:
    """The sessions the cache loads through from now on."""
    sessions = []
    load = cached.store_for

    def remember(dt, session):
        sessions.append(session)
        return load(dt, session)

    monkeypatch.setattr(cached, "store_for", remember)
    return sessions


@separate_sessions
@pytest.mark.skipif(_dialect() == "sqlite", reason="SQLite reads in the request's session")
@pytest.mark.asyncio
async def test_a_miss_reads_the_latest_commit_not_the_request_snapshot(ctx, monkeypatch):
    """The load runs in a session of its own (a REPEATABLE READ transaction would
    otherwise hand an older row to the cache)."""
    sessions = _load_sessions(monkeypatch)
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    assert sessions and sessions[0] is not ctx.db._session()


class _Pooled:
    """Stands in for StaticPool: the engine then counts as one with a pool."""


def _single_writer(monkeypatch, *, writer: bool) -> None:
    """Read as a single-writer backend (SQLite in a file) would - the request's
    transaction a writer (BEGIN IMMEDIATE) or not."""
    monkeypatch.setattr(cached, "StaticPool", _Pooled)
    monkeypatch.setattr(cached, "dialect_for", lambda _engine: _Sqlite(writer))


class _Sqlite:
    single_writer = True

    def __init__(self, writer: bool) -> None:
        self.writer = writer

    def sees_latest_commit(self, _connection) -> bool:
        return self.writer


@pytest.mark.asyncio
async def test_single_writer_miss_reads_in_the_request_session(ctx, monkeypatch):
    """A second connection on SQLite deadlocks a write request: its BEGIN
    IMMEDIATE waits for the request's own write lock - and, once the pool runs
    dry, for a connection the waiting requests hold."""
    _single_writer(monkeypatch, writer=True)
    sessions = _load_sessions(monkeypatch)
    await ctx.db._session().execute(text("select 1"))  # the transaction is open
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    assert sessions == [ctx.db._session()]  # a writer's snapshot is current: cached


@pytest.mark.asyncio
async def test_single_writer_miss_with_a_fresh_snapshot_is_cached(ctx, monkeypatch):
    _single_writer(monkeypatch, writer=False)
    await ctx.db._session().commit()  # no transaction: the read starts one now
    loads = await _loads(monkeypatch)
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    assert loads == ["SystemSettings"]


@pytest.mark.asyncio
async def test_single_writer_miss_in_an_older_read_snapshot_is_not_cached(ctx, monkeypatch):
    """A reader's snapshot may predate a commit that dropped the row: served to
    the request, never handed to the cache."""
    _single_writer(monkeypatch, writer=False)
    await ctx.db._session().execute(text("select 1"))  # an older snapshot
    loads = await _loads(monkeypatch)
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    await ctx.db.get_single_value("SystemSettings", "report_timeout")
    assert loads == ["SystemSettings", "SystemSettings"]


@pytest.mark.asyncio
async def test_a_direct_document_save_drops_it(ctx):
    assert (await SystemSettings.get_cached()).report_timeout is None
    settings = await SystemSettings.get_doc()
    settings.report_timeout = 42
    settings.password_min_length = 8
    await settings.save()
    await ctx.db._session().commit()
    assert (await SystemSettings.get_cached()).report_timeout == 42


@pytest.mark.asyncio
async def test_default_only_for_none(ctx):
    await ctx.db.set_value(
        "SystemSettings", "SystemSettings", {"report_timeout": 0, "app_name": None}
    )
    await ctx.db._session().commit()
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout", 60) == 0
    assert await ctx.db.get_single_value("SystemSettings", "app_name", "Ґрунт") == "Ґрунт"


@pytest.mark.asyncio
async def test_each_reader_gets_its_own_copy(ctx):
    mine = await SystemSettings.get_cached()
    mine.app_name = "changed"
    row = await ctx.db.get_cached_doc("SystemSettings")
    row["app_name"] = "changed too"
    assert (await SystemSettings.get_cached()).app_name is None


@pytest.mark.asyncio
async def test_documents_by_name_and_missing_ones(ctx):
    await ctx.new_doc("Role", {"role_name": "Clerk"})
    await ctx.db._session().commit()
    role = await ctx.db.get_cached_doc("Role", "Clerk")
    assert role.role_name == "Clerk"
    assert await ctx.db.get_cached_value("Role", "Clerk", "role_name") == "Clerk"

    await ctx.save_doc("Role", "Clerk", {"description": "Front desk"})
    await ctx.db._session().commit()
    assert (await ctx.db.get_cached_doc("Role", "Clerk")).description == "Front desk"

    with pytest.raises(Exception) as missing:
        await ctx.db.get_cached_doc("Role", "Nobody")
    assert getattr(missing.value, "status_code", None) == 404


@pytest.mark.asyncio
async def test_a_singleton_without_its_row_reads_as_none(ctx):
    meta = await ctx.get_meta("SystemSettings")
    await ctx.db._session().execute(meta.table.delete())
    cached.forget_cached("SystemSettings")
    s = await SystemSettings.get_cached()
    assert s.app_name is None and s.password_min_length is None
    await ctx.db._session().rollback()


@pytest.mark.asyncio
async def test_a_direct_save_drops_the_list_and_document_caches(ctx, monkeypatch):
    """``await doc.save()`` past the facade reaches the document API's caches too
    (the auth user cache: a role change must not wait for the TTL)."""
    from grunt.auth.doctypes.Role.role import Role
    from grunt.document.api import documents

    await ctx.new_doc("Role", {"role_name": "Clerk"})
    await ctx.db._session().commit()
    await documents.doc_cache.set("Role", "Clerk", {"role_name": "Clerk"})
    lists: list[str] = []
    invalidate = documents.query_cache.invalidate_doctype

    async def spy(doctype):
        lists.append(doctype)
        await invalidate(doctype)

    monkeypatch.setattr(documents.query_cache, "invalidate_doctype", spy)

    role = await Role.get_doc("Clerk")
    role.description = "Front desk"
    await role.save()
    await ctx.db._session().commit()

    assert await documents.doc_cache.get("Role", "Clerk") is None
    assert "Role" in lists
