import json
from datetime import UTC, datetime, timedelta
from typing import Any

from taskiq import TaskiqMessage, TaskiqMiddleware, TaskiqResult

from grunt.local import system_context
from grunt.log import log
from grunt.tasks import job_log
lazy from grunt.site import maintenance

# grunt.monitoring.perf and grunt.progress are imported in the methods: both
# import grunt, which reaches (through the outbox) grunt.tasks.broker - and the
# broker imports this module.

_ARGS_PREVIEW_MAX = 2000
# Bigger arguments are not kept whole: such a job can't be retried from the desk.
_ARGS_STORE_MAX = 64 * 1024


def _retry_info(message: TaskiqMessage) -> tuple[bool, int, int, float]:
    """Return (will_retry, attempt_number, max_retries, delay_seconds) for this failure."""
    retry_on_error = message.labels.get("retry_on_error", False)
    if isinstance(retry_on_error, str):
        retry_on_error = retry_on_error.lower() == "true"

    attempt = int(message.labels.get("_retries", 0)) + 1
    max_retries = int(message.labels.get("max_retries", 3))
    delay = float(message.labels.get("delay", 60))

    will_retry = bool(retry_on_error) and attempt < max_retries
    return will_retry, attempt, max_retries, delay


class MaintenancePauseMiddleware(TaskiqMiddleware):
    """A task of a site in maintenance mode waits until the mode ends - it stays
    taken, not failed or re-queued (the works are short). Comes first, so
    nothing of the task runs before."""

    async def pre_execute(self, message: TaskiqMessage) -> TaskiqMessage:
        # A task for a given site (``site=`` argument) waits for that one.
        target = message.kwargs.get("site")
        site = target if isinstance(target, str) and target else maintenance.context_site()
        if site and maintenance.is_active(site):
            log.info("tasks.paused_maintenance", task=message.task_name, site=site)
            await maintenance.wait_until_off(site)
        return message


class BackgroundTaskLoggingMiddleware(TaskiqMiddleware):
    """Records unrecoverable background-task failures to ``ErrorLog``.

    Successful runs are not persisted anywhere in the DB. Every task used to
    get a ``BackgroundTaskLog`` row on start (and an update on finish), which
    turned routine traffic - the 5-minute email-queue tick, a notification
    rule check on every matching document write, every ``enqueue_doc()``
    call - into permanent rows nobody read. Mirrors Frappe's model: ad-hoc
    ``frappe.enqueue`` jobs live transiently in Redis/RQ, and only unhandled
    errors ever reach the DB (their ``Error Log``).
    """

    async def on_error(
        self, message: TaskiqMessage, result: TaskiqResult[Any], exception: BaseException
    ) -> None:
        """Called if an unhandled error occurs."""
        will_retry, attempt, _, delay = _retry_info(message)

        if will_retry:
            next_attempt = datetime.now(UTC) + timedelta(seconds=delay)
            log.info(
                "tasks.retry_scheduled",
                task=message.task_name,
                attempt=attempt,
                next_attempt=next_attempt.isoformat(),
            )
            return

        try:
            args_str = json.dumps({"args": message.args, "kwargs": message.kwargs}, default=str)
            if len(args_str) > _ARGS_PREVIEW_MAX:
                args_str = args_str[:_ARGS_PREVIEW_MAX] + "... [TRUNCATED]"
        except Exception:
            args_str = ""
        arguments = _arguments(message)

        try:
            from grunt.monitoring.error_log import record_error
            from grunt.site.manager import site_manager

            site = site_manager.get_active_site()
            maker = site_manager.get_session_maker(site)
            eng = site_manager.get_engine(site)
            async with maker() as session, system_context(session, eng):
                await record_error(
                    exc=exception,
                    message=f"{exception}\n\nAttempt: {attempt}\nArguments: {args_str}",
                    context="Background Task",
                    method=message.task_name,
                    task_arguments=arguments,
                    session=session,
                )
                await session.commit()

        except Exception:
            log.error(
                "tasks.error_logging_failed",
                task_id=message.task_id,
                task=message.task_name,
                exc_info=True,
            )


def _arguments(message: TaskiqMessage) -> str | None:
    """The task's arguments as JSON to send again (grunt.tasks.retry), or None
    when they are too big or not plain JSON - ``default=str`` would retry
    with strings in place of the values."""
    try:
        text = json.dumps({"args": message.args, "kwargs": message.kwargs}, ensure_ascii=False)
    except TypeError, ValueError:
        return None
    return text if len(text.encode()) <= _ARGS_STORE_MAX else None


class TaskPerfMiddleware(TaskiqMiddleware):
    """Feeds every finished task run into the perf stats (kind ``Task``)."""

    def post_execute(self, message: TaskiqMessage, result: TaskiqResult[Any]) -> None:
        from grunt.monitoring import perf

        perf.record("Task", message.task_name, result.execution_time * 1000, error=result.is_err)


class TaskProgressMiddleware(TaskiqMiddleware):
    """Exposes the running task's id to :mod:`grunt.progress` (``current_job``).

    taskiq runs ``pre_execute`` and an async task in the same asyncio task, so
    the context var reaches ``track_progress`` - which then keeps the progress
    under this id for the «Active Background Tasks» list.
    """

    def pre_execute(self, message: TaskiqMessage) -> TaskiqMessage:
        from grunt.progress import current_job

        current_job.set(message.task_id)
        return message

    def post_execute(self, message: TaskiqMessage, result: TaskiqResult[Any]) -> None:
        from grunt.progress import current_job

        current_job.set(None)


class ScheduledJobLogMiddleware(TaskiqMiddleware):
    """Records the run of a task the scheduler enqueued (grunt.tasks.job_log).

    The scheduler passes the run in the labels: job name, cron, start and -
    for a job whose every run is logged - the id of its open ScheduledJobLog
    row. A failure that will be retried records nothing yet (the retry
    re-sends the same labels).
    """

    async def post_execute(self, message: TaskiqMessage, result: TaskiqResult[Any]) -> None:
        labels = message.labels
        job_name = labels.get(job_log.JOB_LABEL)
        log_id = labels.get(job_log.LOG_LABEL)
        if not job_name and not log_id:
            return
        if result.is_err and _retry_info(message)[0]:
            return
        await job_log.finish_job(
            str(job_name) if job_name else None,
            str(labels.get(job_log.CRON_LABEL) or ""),
            _started_at(labels.get(job_log.STARTED_LABEL)),
            str(log_id) if log_id else None,
            error=(result.error or "Task failed") if result.is_err else None,
        )


def _started_at(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return datetime.now(UTC)
