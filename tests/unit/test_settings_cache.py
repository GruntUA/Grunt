"""Cached document reads (grunt.db.cached): ``Cls.get_cached``,
``grunt.db.get_cached_doc`` / ``get_cached_value`` / ``get_single_value``."""

import pytest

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


@pytest.mark.asyncio
async def test_an_uncommitted_write_is_not_cached_for_others(ctx, monkeypatch):
    await ctx.db.set_value("SystemSettings", "SystemSettings", "report_timeout", 30)
    # This transaction sees its own write, past the cache...
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") == 30
    await ctx.db._session().rollback()
    # ...which never stored it: after the rollback the old value is read again.
    assert await ctx.db.get_single_value("SystemSettings", "report_timeout") is None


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
