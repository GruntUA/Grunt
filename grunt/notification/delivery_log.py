"""``NotificationDelivery`` rows - one per (notification × recipient × channel).

Kept apart from the channels and the dispatcher (:mod:`grunt.notification.delivery`):
the email queue and the push sender update the outcome of a delivery they
carried out, and must not import the channels that import them.
"""

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from grunt.db.api import GruntDB
from grunt.local import require_session, system_context
from grunt.log import log

_db = GruntDB()  # stateless: reads through the context's session

DOCTYPE = "NotificationDelivery"

Status = Literal["Queued", "Sent", "Skipped", "Error"]


# The deliveries recorded while :func:`trial` is on (``None`` - it is off).
_trial: ContextVar[list[dict[str, Any]] | None] = ContextVar("grunt_delivery_trial", default=None)


@contextmanager
def trial() -> Iterator[list[dict[str, Any]]]:
    """A trial run (an automation's - it is rolled back): the deliveries
    recorded inside the block are collected for its report, and a channel
    that sends at once instead of after the commit (not ``trial_safe``) is
    skipped (:mod:`grunt.notification.delivery`) - a rollback can't take
    back a text message."""
    found: list[dict[str, Any]] = []
    token = _trial.set(found)
    try:
        yield found
    finally:
        _trial.reset(token)


def in_trial() -> bool:
    return _trial.get() is not None


def new_id() -> str:
    """A delivery's name, known before its row exists (a channel may pass it on)."""
    return f"nd-{secrets.token_urlsafe(9)}"


async def record(row: dict[str, Any], *, session: AsyncSession | None = None) -> None:
    """Insert one delivery row (raw insert: a log, no hooks)."""
    captured = _trial.get()
    if captured is not None:
        captured.append(dict(row))
    now = datetime.now(UTC)
    async with system_context(session or require_session()):
        await _db.insert_one(
            DOCTYPE,
            {
                "owner": "system",
                "created_at": now,
                "modified_at": now,
                "modified_by": "system",
                **row,
                "reason": (row.get("reason") or None) and str(row["reason"])[:1000],
                "subject": (row.get("subject") or "")[:500],
            },
        )


async def settle(
    filters: dict[str, Any],
    status: Status,
    *,
    reason: str | None = None,
    **links: str | None,
) -> int:
    """Set the outcome of the deliveries matching *filters* - best-effort.

    ``settle({"email_queue": qid}, "Sent", email_message=mid)`` - the email
    queue after sending; ``settle({"name": did}, "Skipped", reason=...)`` - the
    push sender.
    """
    values: dict[str, Any] = {
        "status": status,
        "reason": reason[:1000] if reason else None,
        "modified_at": datetime.now(UTC),
        **{k: v for k, v in links.items() if v},
    }
    try:
        return await _db.bulk_update(DOCTYPE, filters, values)
    except Exception:
        log.exception("notification.delivery_settle_failed", filters=filters)
        return 0
