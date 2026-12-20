"""Running a failed job again (#480): a failed task's ErrorLog row keeps its
arguments and Retry sends the same task with them (changed ones - System
Manager only); a scheduled job can be fired now."""

import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest
from taskiq import TaskiqMessage

import grunt.tasks.retry as retry
from grunt.errors import APIError
from grunt.tasks import middleware

# The functions themselves: the whitelist wrapper checks the caller's permission.
retry_failed_task = inspect.unwrap(retry.retry_failed_task)
run_scheduled_job = inspect.unwrap(retry.run_scheduled_job)


class FakeTask:
    def __init__(self):
        self.sent: list[tuple[tuple, dict]] = []

    async def kiq(self, *args, **kwargs):
        self.sent.append((args, kwargs))
        return SimpleNamespace(task_id="new-task")


@pytest.fixture
def task(monkeypatch):
    fake = FakeTask()
    monkeypatch.setattr(
        retry.broker, "find_task", lambda name: fake if name == "app.tasks:work" else None
    )
    return fake


@pytest.fixture
def manager(monkeypatch):
    held = {"System Manager": True}

    async def has_roles(roles, *, user=None):
        return any(held.get(r) for r in roles)

    monkeypatch.setattr(retry, "has_roles", has_roles)
    return held


async def _error_log(**values) -> str:
    from grunt.document.api import documents

    doc = await documents.new_doc(
        "ErrorLog", {"title": "boom", "context": "Background Task", **values}
    )
    return doc.name


def _message(*args, **kwargs) -> TaskiqMessage:
    return TaskiqMessage(
        task_id="t1", task_name="app.tasks:work", labels={}, args=list(args), kwargs=kwargs
    )


def test_arguments_kept_as_plain_json():
    kept = middleware._arguments(_message("A-1", 2, force=True))
    assert kept is not None and json.loads(kept) == {"args": ["A-1", 2], "kwargs": {"force": True}}
    assert middleware._arguments(_message(object())) is None
    assert middleware._arguments(_message("x" * (middleware._ARGS_STORE_MAX + 1))) is None
    # The limit is in bytes: Cyrillic takes two each.
    assert middleware._arguments(_message("ї" * (middleware._ARGS_STORE_MAX // 2))) is None


@pytest.mark.asyncio
async def test_retry_sends_same_task_with_kept_arguments(ctx, task, manager):
    name = await _error_log(
        method="app.tasks:work", task_arguments=json.dumps({"args": ["A-1"], "kwargs": {"n": 2}})
    )
    assert await retry_failed_task(name) == {"task_id": "new-task"}
    assert task.sent == [(("A-1",), {"n": 2})]


@pytest.mark.asyncio
async def test_changed_arguments_need_system_manager(ctx, task, manager):
    name = await _error_log(method="app.tasks:work", task_arguments='{"args": [], "kwargs": {}}')
    changed = '{"args": ["B-2"], "kwargs": {}}'
    await retry_failed_task(name, changed)
    assert task.sent == [(("B-2",), {})]

    manager["System Manager"] = False
    with pytest.raises(APIError):
        await retry_failed_task(name, changed)
    await retry_failed_task(name)  # the kept arguments stay allowed
    assert task.sent[-1] == ((), {})


@pytest.mark.asyncio
async def test_retry_refuses_what_it_cannot_send(ctx, task, manager):
    unknown = await _error_log(method="os:system", task_arguments='{"args": ["rm"], "kwargs": {}}')
    not_kept = await _error_log(method="app.tasks:work")
    http = await _error_log(context="HTTP Request", method="/api/x")
    for name in (unknown, not_kept, http):
        with pytest.raises(APIError):
            await retry_failed_task(name)
    for bad in ('["not", "an", "object"]', "{not json"):
        with pytest.raises(APIError):
            await retry_failed_task(await _error_log(method="app.tasks:work"), bad)
    assert task.sent == []


def test_a_task_only_the_worker_imports_is_found(monkeypatch):
    """The web process imports the bench's task modules once on a miss - never
    the module the stored name points to."""
    fake = FakeTask()
    registered: dict[str, FakeTask] = {}
    imported: list[object] = []

    def import_task_modules(apps_dir):
        imported.append(apps_dir)
        registered["app.tasks:late"] = fake

    monkeypatch.setattr(retry.broker, "find_task", registered.get)
    monkeypatch.setattr(retry, "import_task_modules", import_task_modules)
    retry._import_all_task_modules.cache_clear()

    assert retry._find_task("app.tasks:late") is fake
    assert retry._find_task("os:system") is None
    assert len(imported) == 1
    retry._import_all_task_modules.cache_clear()


@pytest.mark.asyncio
async def test_run_scheduled_job_now(monkeypatch):
    ran: list[str] = []

    async def fire():
        ran.append("fired")

    jobs = {"server_script:Nightly": SimpleNamespace(func=fire)}
    monkeypatch.setattr(retry.scheduler, "get_job", jobs.get)
    assert await run_scheduled_job("Nightly") is True
    await asyncio.gather(*retry._running)
    assert ran == ["fired"]
    with pytest.raises(APIError):
        await run_scheduled_job("missing")
