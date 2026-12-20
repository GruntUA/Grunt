"""Cron jobs of the framework and the apps (APScheduler).

The scheduler lives in the web server. With several web processes exactly one
of them - the leader - fires the jobs: it holds the Redis key
``grunt:scheduler:leader`` and renews it every few seconds; the others keep the
same jobs registered but paused and take over within ``LEADER_TTL`` seconds
once the leader stops renewing (crash, restart). Without Redis there is a single
process and it simply runs the scheduler.
"""

import asyncio
import importlib
import os
import socket
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.base import STATE_STOPPED
from apscheduler.triggers.cron import CronTrigger

from grunt.config import settings
from grunt.db.write_intent import write_intent
from grunt.log import log
from grunt.site import maintenance
from grunt.tasks.job_log import (
    CRON_LABEL,
    JOB_LABEL,
    LOG_LABEL,
    STARTED_LABEL,
    fail_stale_job_logs,
    finish_job,
    logs_every_run,
    open_job_log,
)
from grunt.utils.aio import cancel_and_wait
from grunt.utils.redis import connect

# Global scheduler instance
scheduler = AsyncIOScheduler()

LEADER_KEY = "grunt:scheduler:leader"
LEADER_TTL = 30
_RENEW_EVERY = 10

# Who holds the leader key: shown by «Стан системи»; the suffix keeps a reused
# pid (containers) from looking like the previous holder.
IDENTITY = f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:6]}"

# Extend / delete the key only while it is still ours.
_RENEW = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

is_leader = False
_election: asyncio.Task[None] | None = None

# Handlers from hooks' scheduler_events that could not be registered
# (path -> error) - shown by the «Стан системи» report instead of only a log line.
failed_jobs: dict[str, str] = {}


def register_scheduler_events(events: dict[str, list[str | dict]]) -> None:
    """Register scheduled tasks from a dictionary (e.g. from app's hooks.py).

    Format:
    {
        "all": ["path.to.task", ...],
        "cron": [
            {"handler": "path.to.task", "expression": "0 * * * *"}
        ]
    }

    A dict item may also set ``"log_runs"``: True keeps every run in the
    Scheduled Job Log, False only the failed ones (the default for jobs
    that fire more often than hourly - see grunt.tasks.job_log).
    """
    for event_type, tasks in events.items():
        # Support dict form for "cron": {"expr": ["handler", ...]} as well as list form
        if event_type == "cron" and isinstance(tasks, dict):
            expanded: list = []
            for expr, handlers in tasks.items():
                if isinstance(handlers, str):
                    handlers = [handlers]
                for h in handlers:
                    expanded.append({"handler": h, "expression": expr})
            tasks = expanded

        if not isinstance(tasks, list):
            tasks = [tasks]

        for item in tasks:
            path = item if isinstance(item, str) else item.get("handler")

            # Map standard event names to Cron
            cron_expr = None
            if event_type == "all":
                cron_expr = "*/1 * * * *"  # Every minute (or as configured)
            elif event_type == "hourly":
                cron_expr = "0 * * * *"
            elif event_type == "daily":
                cron_expr = "0 0 * * *"
            elif event_type == "weekly":
                cron_expr = "0 0 * * 0"
            elif event_type == "monthly":
                cron_expr = "0 0 1 * *"
            elif event_type == "cron":
                cron_expr = item.get("expression") if isinstance(item, dict) else None

            if not cron_expr or not path:
                log.warning("scheduler.invalid_task", event_type=event_type, item=item)
                continue

            log_runs = item.get("log_runs") if isinstance(item, dict) else None
            _add_scheduled_job(path, cron_expr, log_runs=log_runs)


def _add_scheduled_job(
    path: str,
    cron_expr: str,
    *args: Any,
    job_id: str | None = None,
    log_runs: bool | None = None,
) -> None:
    """Run the function at dotted *path* with *args* on *cron_expr*.

    By path, so the scheduler does not import the modules whose jobs it runs.
    *job_id* names the job (its log and state rows); the path by default.
    """
    job_id = job_id or path
    try:
        module_path, func_name = path.rsplit(".", 1)
        module = importlib.import_module(module_path)
        task_fn = getattr(module, func_name)

        async def trigger_task():
            log.info("scheduler.triggering_task", path=path)
            await _run_logged(job_id, cron_expr, task_fn, *args, log_runs=log_runs)

        scheduler.add_job(
            trigger_task,
            CronTrigger.from_crontab(cron_expr),
            id=job_id,
            replace_existing=True,
        )
        failed_jobs.pop(job_id, None)
        log.info("scheduler.job_added", path=path, cron=cron_expr)

    except (ImportError, AttributeError, ValueError) as e:
        failed_jobs[job_id] = str(e)
        log.warning("scheduler.register_failed", path=path, error=str(e))


async def start_scheduler() -> None:
    """Register the jobs; run them here if this process is (or becomes) the leader."""
    global _election
    _register_framework_jobs()
    await _register_server_script_jobs()
    if not settings.redis_url:
        await _lead()
        return
    if _election is None or _election.done():
        _election = asyncio.create_task(_elect())


async def _lead() -> None:
    global is_leader
    is_leader = True
    if scheduler.state == STATE_STOPPED:
        scheduler.start()
    else:
        scheduler.resume()
    log.info("scheduler.started", identity=IDENTITY)
    await fail_stale_job_logs()


def _step_down() -> None:
    global is_leader
    is_leader = False
    if scheduler.running:
        scheduler.pause()
    log.warning("scheduler.leadership_lost", identity=IDENTITY)


async def _elect() -> None:
    """Hold (or wait for) the leader key until cancelled.

    While Redis is unreachable a leader keeps running - no other process can
    take the key either. When Redis is back and the key expired meanwhile,
    whoever sets it first leads and a former leader whose renewal fails
    steps down, so jobs overlap for at most ``_RENEW_EVERY`` seconds.
    """
    client = connect(socket_connect_timeout=2, socket_timeout=5)
    try:
        while True:
            try:
                if is_leader:
                    if not await client.eval(_RENEW, 1, LEADER_KEY, IDENTITY, LEADER_TTL):  # pyright: ignore[reportGeneralTypeIssues]
                        _step_down()
                elif await client.set(LEADER_KEY, IDENTITY, nx=True, ex=LEADER_TTL):
                    await _lead()
            except Exception as exc:  # noqa: BLE001 - retried on the next round
                log.warning("scheduler.election_failed", error=str(exc))
            await asyncio.sleep(_RENEW_EVERY)
    finally:
        if is_leader:
            with suppress(Exception):
                await client.eval(_RELEASE, 1, LEADER_KEY, IDENTITY)  # pyright: ignore[reportGeneralTypeIssues]
        with suppress(Exception):
            await client.aclose()


async def current_leader() -> str | None:
    """Identity of the process running the jobs (None: nobody)."""
    if not settings.redis_url:
        return IDENTITY if is_leader else None
    client = connect(socket_connect_timeout=1, socket_timeout=2)
    try:
        value = await client.get(LEADER_KEY)
    finally:
        await client.aclose()
    return value.decode() if isinstance(value, bytes) else value


def _register_framework_jobs() -> None:
    """Register built-in framework recurring tasks."""
    _add_scheduled_job("grunt.email.tasks.process_email_queue", "*/5 * * * *")  # every 5 min
    _add_scheduled_job("grunt.email.tasks.pull_from_accounts", "*/10 * * * *")  # every 10 min
    # Letters on documents left unanswered (EmailAccount.notify_if_unreplied).
    _add_scheduled_job("grunt.email.tasks.check_unreplied", "*/5 * * * *")  # every 5 min
    _add_scheduled_job("grunt.tasks.auto_repeat.run_auto_repeats", "0 1 * * *")  # 01:00 daily
    _add_scheduled_job("grunt.notification.sla.check_deadlines", "*/10 * * * *")  # every 10 min
    _add_scheduled_job("grunt.notification.date_rules.check_date_rules", "0 8 * * *")  # 08:00
    # "N minutes before / after" rules (date_rules.MINUTE_WINDOW is twice this).
    _add_scheduled_job("grunt.notification.date_rules.check_minute_rules", "*/5 * * * *")
    # Automations: by cron (their next_run) and by a date field.
    _add_scheduled_job("grunt.automation.scheduler.run_scheduled", "* * * * *")  # every minute
    _add_scheduled_job("grunt.automation.scheduler.run_date_automations", "0 8 * * *")  # 08:00
    _add_scheduled_job("grunt.tasks.reminders.send_reminders", "* * * * *")  # every minute
    # Outbox retries and messages a crashed delivery left behind (new ones go out on commit).
    _add_scheduled_job("grunt.outbox.deliver", "* * * * *")  # every minute
    # Page views gathered in Redis -> view_count (no-op without Redis).
    _add_scheduled_job("grunt.website.views.flush", "* * * * *")  # every minute

    digest = "grunt.email.tasks.send_notification_digest"
    _add_scheduled_job(digest, "0 8 * * *", "daily", job_id="grunt.digest.daily")
    _add_scheduled_job(digest, "0 8 * * 1", "weekly", job_id="grunt.digest.weekly")

    # Hourly check; the backup itself runs when SystemSettings' interval has passed.
    _add_scheduled_job("grunt.backups.tasks.scheduled_backup", "15 * * * *")
    _add_scheduled_job("grunt.tasks.retention.purge_expired_documents", "0 3 * * *")  # daily 03:00
    _add_scheduled_job("grunt.auth.tasks.close_idle_sessions", "5 * * * *")  # hourly
    _add_scheduled_job("grunt.storage.tasks.collect_garbage", "30 3 * * *")  # daily 03:30
    # Planner statistics + freed pages back to the OS (SQLite; no-op on PostgreSQL).
    _add_scheduled_job("grunt.tasks.db_maintenance.run_maintenance", "45 3 * * *")  # daily 03:45
    # Old files into cloud storage (no-op without a StorageRemote «Move old files here»).
    _add_scheduled_job("grunt.storage.cloud.tasks.offload_files", "0 4 * * *")  # daily 04:00
    _add_scheduled_job("grunt.tasks.todo_reminders.send_due_reminders", "0 8 * * *")  # daily 08:00
    # Each report's own send time (Report.schedule_time, site time zone).
    _add_scheduled_job("grunt.reports.delivery.send_scheduled_reports", "* * * * *")

    log.info("scheduler.framework_jobs_registered")


async def _register_server_script_jobs() -> None:
    """Load all enabled Scheduler-Event server scripts from DB and register as cron jobs."""
    try:
        from grunt.db.session import async_session_factory
        from grunt.scripting.server_script import ServerScriptRunner

        runner = ServerScriptRunner()
        async with async_session_factory() as session:
            scripts = await runner.load_scheduler_scripts(session)

        for entry in scripts:
            cron_expr = entry.get("cron") or "0 * * * *"
            script_name = entry["name"]
            script_code = entry["script"]
            _register_server_script_cron(script_name, script_code, cron_expr)

        if scripts:
            log.info("scheduler.server_scripts_loaded", count=len(scripts))
    except Exception as exc:
        log.warning("scheduler.server_scripts_load_failed", error=str(exc))


async def run_scheduled_script(name: str, script: str) -> None:
    """One run of a "Scheduler Event" server script, as the system: its
    ``grunt.save_doc`` & co. go through the document pipeline, which needs a
    user to check and stamp."""
    from grunt.db.session import async_session_factory
    from grunt.local import system_context
    from grunt.scripting.server_script import ServerScriptRunner

    async with async_session_factory() as session, system_context(session):
        result = await ServerScriptRunner().execute(
            script, session=session, trusted=True, user="system"
        )
    if result.output:
        log.debug("scheduler.server_script_output", name=name, output=result.output)


def _register_server_script_cron(name: str, script: str, cron_expr: str) -> None:
    """Register a single server script as an APScheduler cron job."""

    async def _execute() -> None:
        await run_scheduled_script(name, script)

    async def _run() -> None:
        log.info("scheduler.server_script_run", name=name)
        await _run_logged(name, cron_expr, _execute)

    try:
        scheduler.add_job(
            _run,
            CronTrigger.from_crontab(cron_expr),
            id=f"server_script:{name}",
            replace_existing=True,
        )
        log.info("scheduler.server_script_registered", name=name, cron=cron_expr)
    except Exception as exc:
        log.warning("scheduler.server_script_register_failed", name=name, error=str(exc))


async def _run_logged(
    job_name: str,
    cron_expr: str,
    task_fn: Callable[..., Awaitable[Any]],
    *args: Any,
    log_runs: bool | None = None,
) -> None:
    """Run one scheduler firing and record it (grunt.tasks.job_log).

    A TaskIQ task is only enqueued here: the run rides in its labels and
    ``ScheduledJobLogMiddleware`` records it once a worker has run it.

    Runs in the web process, which defaults to a deferred ``BEGIN``: on SQLite
    the log row and inline jobs write, so take the write lock up front
    (grunt/db/write_intent.py) - else a concurrent request's commit fails
    them with "database is locked".
    """
    if maintenance.is_active():  # read-only site: the firing is skipped, not logged
        log.info("scheduler.skipped_maintenance", job=job_name)
        return
    started_at = datetime.now(UTC)
    with write_intent():
        log_id = (
            await open_job_log(job_name, cron_expr) if logs_every_run(cron_expr, log_runs) else None
        )
        kicker = getattr(task_fn, "kicker", None)
        try:
            if kicker is None:
                await task_fn(*args)
            else:
                labels = {
                    JOB_LABEL: job_name,
                    CRON_LABEL: cron_expr,
                    STARTED_LABEL: started_at.isoformat(),
                }
                if log_id:
                    labels[LOG_LABEL] = log_id
                await kicker().with_labels(**labels).kiq(*args)
                return
        except Exception as exc:
            log.error("scheduler.job_failed", job_name=job_name, error=str(exc))
            await finish_job(job_name, cron_expr, started_at, log_id, error=exc)
            return
        await finish_job(job_name, cron_expr, started_at, log_id)


async def stop_scheduler() -> None:
    global _election, is_leader
    if _election is not None:
        # Cancelling releases the key, so another process takes over at once.
        await cancel_and_wait(_election)
        _election = None
    is_leader = False
    if scheduler.running:
        scheduler.shutdown()
        log.info("scheduler.stopped")
