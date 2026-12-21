"""Worker entry point: ``taskiq worker grunt.tasks.worker:broker``.

TaskIQ runs the worker in its own process and imports only the broker
module, so a task is unknown to the worker unless the module defining it was
imported - the web app gets those imports for free (routes, scheduler,
hooks), the worker does not. Here every module that declares a task
(``@task`` / ``@retryable_task`` at the top level) is imported: the
framework's own and each app's under ``bench/apps/<app>/<app>/``.

On start the worker boots like the web server (``grunt.startup.lifespan.boot``:
sites, DocType registry, installed apps' hooks) - minus the scheduler, which
runs in the web process and only enqueues.
"""

import asyncio
from pathlib import Path

from taskiq import TaskiqEvents, TaskiqState

from grunt.cache import bus
from grunt.db.maintenance_guard import enable_guard_for_process
from grunt.db.write_intent import set_process_default
from grunt.log import log
from grunt.monitoring import perf
from grunt.site.manager import site_manager
from grunt.startup.lifespan import backfill_search_indexes, boot
from grunt.tasks.broker import broker
from grunt.tasks.discovery import import_task_modules
from grunt.tasks.redis_introspect import prune_dead_consumers, unregister_consumer
from grunt.utils.aio import cancel_and_wait

__all__ = ["broker", "import_task_modules"]


def _apps_dir() -> Path | None:
    return site_manager.bench_dir / "apps"


import_task_modules(_apps_dir())

# Tasks write - on SQLite take the write lock at BEGIN (grunt/db/write_intent.py).
set_process_default(True)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _boot_worker(state: TaskiqState) -> None:
    await boot()
    enable_guard_for_process()  # maintenance mode: after boot, which writes (see lifespan)
    bus.start()
    try:
        if removed := await prune_dead_consumers():
            log.info("worker.dead_consumers_pruned", count=removed)
    except Exception as e:  # noqa: BLE001 - housekeeping must not stop the worker
        log.warning("worker.prune_consumers_failed", error=str(e))
    state.perf_flush = asyncio.create_task(perf.run_flush_loop())
    state.search_backfill = asyncio.create_task(backfill_search_indexes())


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _stop_worker(state: TaskiqState) -> None:
    for name in ("search_backfill", "perf_flush"):
        if (task := getattr(state, name, None)) is not None:
            await cancel_and_wait(task)
    await bus.stop()
    try:
        await unregister_consumer()
    except Exception as e:  # noqa: BLE001
        log.warning("worker.unregister_consumer_failed", error=str(e))
