"""Maintenance mode: the scheduler skips firings, tasks wait, the outbox waits."""

import asyncio

import pytest
from taskiq import TaskiqMessage

from grunt.site import maintenance
from grunt.site.manager import current_site, site_manager

HOURLY = "0 * * * *"


@pytest.fixture
def active(tmp_path, monkeypatch):
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    site = current_site.get()
    (tmp_path / site).mkdir()
    maintenance.reset_cache()
    maintenance.enable(site, "x")
    yield site
    maintenance.reset_cache()


async def test_scheduler_skips_firing_when_active(active, monkeypatch):
    from grunt.tasks import scheduler

    opened = []
    called = []

    async def open_job_log(*args):
        opened.append(args)
        return "log1"

    async def job():
        called.append(1)

    monkeypatch.setattr(scheduler, "open_job_log", open_job_log)
    await scheduler._run_logged("test.maint", HOURLY, job)

    assert called == []
    assert opened == []


async def test_task_waits_until_disabled(active, monkeypatch):
    from grunt.tasks.middleware import MaintenancePauseMiddleware

    monkeypatch.setattr(maintenance, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(maintenance, "STAT_INTERVAL", 0.0)
    message = TaskiqMessage(task_id="t", task_name="x", labels={}, args=[], kwargs={})

    pending = asyncio.create_task(MaintenancePauseMiddleware().pre_execute(message))
    await asyncio.sleep(0.05)
    assert not pending.done()

    maintenance.disable(active)
    assert await asyncio.wait_for(pending, 1) is message


async def test_task_runs_at_once_when_inactive(active):
    from grunt.tasks.middleware import MaintenancePauseMiddleware

    maintenance.disable(active)
    message = TaskiqMessage(task_id="t", task_name="x", labels={}, args=[], kwargs={})
    assert await asyncio.wait_for(MaintenancePauseMiddleware().pre_execute(message), 1) is message


def test_pause_middleware_runs_first():
    from grunt.tasks.broker import broker
    from grunt.tasks.middleware import MaintenancePauseMiddleware

    assert isinstance(broker.middlewares[0], MaintenancePauseMiddleware)


async def test_outbox_tick_skipped_when_active(active, monkeypatch):
    from grunt import outbox

    delivered = []

    async def deliver_due(session):
        delivered.append(session)
        return 1

    monkeypatch.setattr(outbox, "deliver_due", deliver_due)
    assert await outbox.deliver.original_func() == 0
    assert delivered == []
