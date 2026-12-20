"""Maintenance mode: writes that ride along with reads are skipped quietly -
the request that caused them still succeeds."""

import asyncio

import pytest

import grunt
from grunt.site import maintenance
from grunt.site.manager import current_site, site_manager


@pytest.fixture
def active(tmp_path, monkeypatch):
    """The test site in maintenance (its flag in a temporary ``sites/``)."""
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    site = current_site.get()
    (tmp_path / site).mkdir()
    (tmp_path / site / "grunt.site").write_text("{}")
    maintenance.reset_cache()
    maintenance.enable(site, "x")
    yield site
    maintenance.reset_cache()


async def test_api_key_last_used_skipped_in_maintenance(ctx, db_session, active, monkeypatch):
    from grunt.auth import api_key_service as svc
    from tests.test_api_key_last_used import _key

    full_key, _name = await _key(ctx)
    calls = []

    async def spy(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(grunt.db, "set_value", spy)
    assert await svc.authenticate_api_key(full_key, db_session) is not None
    assert calls == []


async def test_page_view_not_counted_in_maintenance(ctx, active, monkeypatch):
    from grunt.website import views

    async def counted(_doctype):
        return True

    applied = []

    async def apply(counts):
        applied.append(counts)

    monkeypatch.setattr(views, "counted", counted)
    monkeypatch.setattr(views, "_apply", apply)
    monkeypatch.setattr(views, "_redis", lambda: None)

    assert await views.record("Page", "home", "1.2.3.4", "Mozilla/5.0") is False
    assert applied == []


async def test_perf_flush_skips_site_in_maintenance(active, monkeypatch):
    from grunt.monitoring import perf

    written = []

    async def write_site(site, stats):
        written.append(site)

    monkeypatch.setattr(perf, "_write_site", write_site)
    monkeypatch.setattr(perf, "_buffers", {active: {("http", "GET /x"): object()}})
    await perf.flush()
    assert written == []


async def test_search_backfill_pauses_in_maintenance(active, monkeypatch, engine):
    from grunt.search.service import search_index_service
    from grunt.startup import lifespan

    filled = []

    async def backfill(_engine):
        filled.append(current_site.get())

    monkeypatch.setattr(search_index_service, "backfill", backfill)
    monkeypatch.setattr(site_manager, "get_engine", lambda _site: engine)
    monkeypatch.setattr(maintenance, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(maintenance, "STAT_INTERVAL", 0.0)

    task = asyncio.create_task(lifespan.backfill_search_indexes())
    await asyncio.sleep(0.05)
    assert filled == []  # waiting for the mode to end

    maintenance.disable(active)
    await asyncio.wait_for(task, 1)
    assert filled == [active]


async def test_search_backfill_other_sites_go_first_and_refused_fill_is_retried(
    active, monkeypatch, engine, tmp_path
):
    from grunt.search.service import search_index_service
    from grunt.startup import lifespan

    (tmp_path / "b.site").mkdir()
    (tmp_path / "b.site" / "grunt.site").write_text("{}")
    filled = []
    refused = []

    async def backfill(_engine):
        site = current_site.get()
        if site == "b.site" and not refused:  # the mode starts in the middle of b's fill
            refused.append(site)
            raise maintenance.MaintenanceModeError()
        filled.append(site)

    monkeypatch.setattr(search_index_service, "backfill", backfill)
    monkeypatch.setattr(site_manager, "get_engine", lambda _site: engine)
    monkeypatch.setattr(maintenance, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(maintenance, "STAT_INTERVAL", 0.0)

    task = asyncio.create_task(lifespan.backfill_search_indexes())
    await asyncio.sleep(0.05)
    assert refused == ["b.site"]
    assert filled == ["b.site"]  # retried; the read-only site still waits

    maintenance.disable(active)
    await asyncio.wait_for(task, 1)
    assert sorted(filled) == sorted(["b.site", active])
