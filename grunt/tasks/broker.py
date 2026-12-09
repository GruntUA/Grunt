import os
import socket
import uuid
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar

from taskiq import AsyncBroker, AsyncTaskiqDecoratedTask, InMemoryBroker, SmartRetryMiddleware
from taskiq.kicker import AsyncKicker
from taskiq_redis import RedisStreamBroker

from grunt.config import settings
from grunt.log import log
from grunt.tasks.middleware import (
    BackgroundTaskLoggingMiddleware,
    MaintenancePauseMiddleware,
    ScheduledJobLogMiddleware,
    TaskPerfMiddleware,
    TaskProgressMiddleware,
)
from grunt.utils.redis import connection_options

_P = ParamSpec("_P")
_R = TypeVar("_R")


# Default retry configuration
_DEFAULT_MAX_RETRIES = 3
_DEFAULT_RETRY_DELAY = 60  # seconds

# Global broker instance
broker: AsyncBroker

_retry_middleware = SmartRetryMiddleware(
    default_retry_count=_DEFAULT_MAX_RETRIES,
    default_delay=_DEFAULT_RETRY_DELAY,
    default_retry_label=False,  # Tasks must opt-in via retry_on_error=True label
)


def _consumer_name() -> str:
    """``host:pid:suffix`` - tells which machine/process a consumer is in the
    Queue Workers list. The random suffix keeps restarts unique: in a container
    the pid is usually the same every time."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


if settings.redis_url:
    broker = RedisStreamBroker(
        settings.redis_url, consumer_name=_consumer_name(), **connection_options()
    ).with_middlewares(
        MaintenancePauseMiddleware(),  # first: nothing of a task runs while it waits
        BackgroundTaskLoggingMiddleware(),
        ScheduledJobLogMiddleware(),
        TaskPerfMiddleware(),
        TaskProgressMiddleware(),
        _retry_middleware,
    )
    log.debug("tasks.broker_initialized", type="redis_stream", url=settings.redis_url)
else:
    # Fallback to In-Memory broker for local dev without Redis
    broker = InMemoryBroker().with_middlewares(
        MaintenancePauseMiddleware(),  # first: nothing of a task runs while it waits
        BackgroundTaskLoggingMiddleware(),
        ScheduledJobLogMiddleware(),
        TaskPerfMiddleware(),
        TaskProgressMiddleware(),
        _retry_middleware,
    )
    log.warning("tasks.broker_initialized", type="in_memory", reason="REDIS_URL not set")


def by_name(name: str) -> AsyncTaskiqDecoratedTask[..., Any] | AsyncKicker[..., Any]:
    """The task registered as *name* (``"module:function"``), to ``.kiq()`` it
    without importing its module - for a lower layer that only nudges a task
    of a higher one. Before that module is loaded the message goes out by name
    without the task's labels (no retries); the worker resolves the name."""
    return broker.find_task(name) or AsyncKicker(name, broker, labels={})


def task[**P, R](func: Callable[P, R]) -> AsyncTaskiqDecoratedTask[P, R]:
    """Decorator to register a background task.

    Usage:
        @task
        async def my_task(param):
            ...
    """
    return broker.task(func)


def retryable_task(
    max_retries: int = _DEFAULT_MAX_RETRIES,
    delay: int = _DEFAULT_RETRY_DELAY,
) -> Callable[[Callable[_P, _R]], AsyncTaskiqDecoratedTask[_P, _R]]:
    """Decorator to register a background task with automatic retry on failure.

    Uses SmartRetryMiddleware to re-enqueue the task after ``delay`` seconds,
    up to ``max_retries`` attempts total.

    Usage:
        @retryable_task()
        async def my_task(param):
            ...

        @retryable_task(max_retries=5, delay=30)
        async def important_task():
            ...
    """

    def decorator(func: Callable[_P, _R]) -> AsyncTaskiqDecoratedTask[_P, _R]:
        return broker.task(
            retry_on_error=True,
            max_retries=max_retries,
            delay=delay,
        )(func)

    return decorator
