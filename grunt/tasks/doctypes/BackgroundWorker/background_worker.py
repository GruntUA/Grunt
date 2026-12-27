from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from redis.asyncio import Redis
from taskiq_redis import RedisStreamBroker

from grunt.document.base import Document
from grunt.i18n import N_, _
from grunt.log import log
from grunt.query.query import Query
from grunt.store.base import DELETE
from grunt.store.virtual import UnavailableError, VirtualStore
from grunt.tasks.redis_introspect import (
    DEAD_CONSUMER_IDLE_MS,
    read_task_info,
    redis_conn,
    s,
    short_task_name,
    stream_broker,
    unavailable_message,
)


class BackgroundWorkerStore(VirtualStore):
    """Live view of the TaskIQ consumer group's members (``XINFO CONSUMERS``).

    Read-only except for ``delete``, which drops a dead consumer's
    registration (``XGROUP DELCONSUMER``) - for a worker process that
    crashed and left an idle entry behind.
    """

    capabilities = frozenset({DELETE})
    not_supported_message = N_(
        "BackgroundWorker is a live view of the consumer group — it can't be created or edited"
    )

    async def rows(self, query: Query) -> list[dict[str, Any]]:
        rows, reason = await self._load_all()
        if reason:
            raise UnavailableError(unavailable_message(reason))
        return rows

    async def delete(self, name: str, *, before: dict[str, Any]) -> None:
        sb = stream_broker()
        if sb is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=_("Redis broker not configured")
            )
        async with redis_conn() as conn:
            if conn is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail=_("Redis unavailable")
                )
            await conn.xgroup_delconsumer(sb.queue_name, sb.consumer_group_name, name)

    @staticmethod
    async def _load_all() -> tuple[list[dict[str, Any]], str | None]:
        """Returns ``(rows, unavailable_reason)`` - reason is ``None`` on a genuine empty list."""
        sb = stream_broker()
        if sb is None:
            return [], "not_configured"

        rows: list[dict[str, Any]] = []
        try:
            async with redis_conn() as conn:
                if conn is None:
                    return [], "not_configured"

                consumers = await conn.xinfo_consumers(sb.queue_name, sb.consumer_group_name)
                now = datetime.now(UTC)
                for c in consumers:
                    name = s(c.get("name"))
                    pending = int(c.get("pending", 0))
                    idle_ms = int(c.get("idle", 0))
                    # ``inactive`` (Redis 7.2+): since the consumer last read or claimed an
                    # entry - not since an ack. -1 until the first read, absent before 7.2.
                    inactive = c.get("inactive")
                    inactive_ms = int(inactive) if inactive is not None else -1
                    rows.append(
                        {
                            "name": name,
                            "worker": name,
                            "status": _status(pending, idle_ms),
                            "pending": pending,
                            "current_tasks": (
                                await _current_tasks(conn, sb, name) if pending else None
                            ),
                            "last_seen": now - timedelta(milliseconds=idle_ms),
                            "last_taken_at": (
                                now - timedelta(milliseconds=inactive_ms)
                                if inactive_ms >= 0
                                else None
                            ),
                        }
                    )
        except Exception as exc:
            log.warning("background_worker.list_failed", error=str(exc))
            return [], "unreachable"

        return rows, None


class BackgroundWorker(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    worker: str | None = None  # Worker
    status: str | None = None  # Status
    pending: int | None = None  # Running tasks
    current_tasks: str | None = None  # Running now
    last_seen: datetime | None = None  # Last seen
    last_taken_at: datetime | None = None  # Last task taken

    # end: auto-generated types

    store_class = BackgroundWorkerStore


# Enough to see what a worker is busy with - one XRANGE per entry.
_MAX_TASKS_SHOWN = 20


async def _current_tasks(conn: Redis, sb: RedisStreamBroker, consumer: str) -> str:
    """``send_reminders, process_email_queue ×2`` - what *consumer* holds right now."""
    entries = await conn.xpending_range(
        sb.queue_name,
        sb.consumer_group_name,
        min="-",
        max="+",
        count=_MAX_TASKS_SHOWN,
        consumername=consumer,
    )
    names: Counter[str] = Counter()
    for entry in entries:
        info = await read_task_info(conn, s(entry["message_id"]))
        names[short_task_name(info.get("task_name")) or _("unknown task")] += 1
    return ", ".join(f"{n} ×{c}" if c > 1 else n for n, c in names.items())


def _status(pending: int, idle_ms: int) -> str:
    """Same "dead" threshold the pruner uses - see ``prune_dead_consumers``."""
    if idle_ms >= DEAD_CONSUMER_IDLE_MS:
        return "Dead"
    return "Busy" if pending else "Idle"
