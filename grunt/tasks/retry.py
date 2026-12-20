"""Running a failed background job again from the desk.

* A failed task (its ``ErrorLog`` row, context «Background Task») is sent
  again by name with the arguments the row kept; a System Manager may change
  them first.
* A scheduled job (``ScheduledJobLog`` / ``ScheduledJobState``) is fired now,
  the same way the scheduler fires it - logged as any other run - instead of
  waiting for its next slot.
"""

import asyncio
import functools
import json
from typing import Any

from grunt.api.context import whitelist
from grunt.db.api import GruntDB
from grunt.errors import forbidden, not_found, unprocessable
from grunt.i18n import _
from grunt.log import log
from grunt.permissions.roles import has_roles
from grunt.site.manager import site_manager
from grunt.tasks.broker import broker
from grunt.tasks.discovery import import_task_modules
from grunt.tasks.scheduler import scheduler

BACKGROUND_TASK = "Background Task"
SYSTEM_MANAGER = "System Manager"

_db = GruntDB()

# Runs started by run_scheduled_job: a task nobody references may be collected.
_running: set[asyncio.Task[Any]] = set()


@functools.cache
def _import_all_task_modules() -> None:
    """Once per process: the bench's task modules, as the worker imports them."""
    import_task_modules(site_manager.bench_dir / "apps")


def _find_task(name: str) -> Any:
    """The task registered as *name*; the bench's task modules are imported
    first if it isn't yet - a module only the worker imports. Never the module
    the name points to: that comes from a stored row."""
    task = broker.find_task(name)
    if task is None:
        _import_all_task_modules()
        task = broker.find_task(name)
    return task


def _parse_arguments(value: str | dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise unprocessable(_("Task arguments must be an object with args and kwargs"))
    args, kwargs = data.get("args") or [], data.get("kwargs") or {}
    if not isinstance(args, list) or not isinstance(kwargs, dict):
        raise unprocessable(_("Task arguments must be an object with args and kwargs"))
    return args, kwargs


@whitelist(method="POST", perm="grunt.system_monitor")
async def retry_failed_task(
    error_log: str, arguments: str | dict[str, Any] | None = None
) -> dict[str, str]:
    """Send the task of the failed run *error_log* again; returns its task id.

    *arguments* (``{"args": [...], "kwargs": {...}}``) replaces the kept ones -
    System Manager only. Only a task the broker knows is sent: the name comes
    from the log row, but the worker would import any ``module:function``.
    """
    row = await _db.get_value(
        "ErrorLog", error_log, ["context", "method", "task_arguments"], as_dict=True
    )
    if row is None:
        raise not_found(_("Error log %(name)s not found") % {"name": error_log})
    if row.context != BACKGROUND_TASK or not row.method:
        raise unprocessable(_("This error did not come from a background task"))
    task = _find_task(row.method)
    if task is None:
        raise unprocessable(_("Unknown background task %(name)s") % {"name": row.method})

    if arguments is not None:
        if not await has_roles([SYSTEM_MANAGER]):
            raise forbidden(_("Only a System Manager can change the task arguments"))
        args, kwargs = _parse_arguments(arguments)
    elif row.task_arguments:
        args, kwargs = _parse_arguments(row.task_arguments)
    else:
        raise unprocessable(_("The task arguments were not kept: it cannot be retried"))

    sent = await task.kiq(*args, **kwargs)
    log.info("tasks.retried", task=row.method, error_log=error_log, task_id=sent.task_id)
    return {"task_id": sent.task_id}


@whitelist(method="POST", perm="grunt.system_monitor")
async def run_scheduled_job(job_name: str) -> bool:
    """Fire the scheduled job *job_name* now. Its run is logged as usual
    (ScheduledJobLog/State); a job of the inline kind runs after the reply."""
    job = scheduler.get_job(job_name) or scheduler.get_job(f"server_script:{job_name}")
    if job is None:
        raise not_found(_("Scheduled job %(name)s not found") % {"name": job_name})
    run = asyncio.create_task(job.func())
    _running.add(run)
    run.add_done_callback(_running.discard)
    log.info("tasks.scheduled_job_run_now", job=job_name)
    return True
