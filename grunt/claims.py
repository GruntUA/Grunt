"""Claims - doing a piece of work once, even when two runs reach it together.

Two runs of a daily job that overlap (a retry, a manual run while the
scheduled one is still going) both find the same work not yet done: the
record of it is written only later, so each check passes. :func:`claim`
writes a row keyed by the work in the caller's transaction; the key is the
primary key of ``grunt_core_claim``, so of two concurrent claims one waits for
the other and fails. A rollback takes the claim back with the work.

A claim says "done" until :func:`prune` removes it - keys name a period
(``automation:<name>:<doc>:<day>``) and the nightly retention job drops the
old ones. The key is stored as its SHA-256, so any length fits the column.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, delete
from sqlalchemy.exc import IntegrityError

from grunt.local import require_session
from grunt.metadata.compiler import CLAIM_TABLE

#: How long claims are kept - well past the period any of their keys names.
KEEP = timedelta(days=7)


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def claim(key: str) -> bool:
    """Claim *key* in the current transaction; ``False`` if it is claimed already."""
    session = require_session()
    try:
        async with session.begin_nested():
            await session.execute(
                CLAIM_TABLE.insert().values(key=_digest(key), created_at=datetime.now(UTC))
            )
    except IntegrityError:
        return False
    return True


async def release(key: str) -> None:
    """Take back a claim of the current transaction - the work turned out to
    be nothing to do, and a later run may try again."""
    await require_session().execute(delete(CLAIM_TABLE).where(CLAIM_TABLE.c.key == _digest(key)))


async def prune(now: datetime | None = None) -> int:
    """Delete the claims older than :data:`KEEP`; returns how many."""
    cutoff = (now or datetime.now(UTC)) - KEEP
    result = await require_session().execute(
        delete(CLAIM_TABLE).where(CLAIM_TABLE.c.created_at < cutoff)
    )
    return cast(CursorResult, result).rowcount or 0
