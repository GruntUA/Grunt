"""Cached reads of whole documents - settings singletons and other hot lookups.

Read here by ``Cls.get_cached()``, ``grunt.db.get_cached_doc`` /
``get_cached_value`` and ``grunt.db.get_single_value``. A document is loaded
once per process (child tables included, no read formulas) and kept until it
is written: every write through the document API or ``grunt.db`` calls
:func:`forget_cached`, which drops it here and - through :mod:`grunt.cache.bus`,
after the commit - in every other process. :data:`TTL_SECONDS` is only the
backstop for a write that bypasses both (raw SQL) or a lost bus message.

No permission checks: a cached read is the system's own (settings, lookups),
like ``grunt.db``.

The cache lives in the process memory, values as stored: a ``Datetime`` stays
a datetime-string exactly as ``get_doc`` gives it, a ``Decimal`` a ``Decimal``.

Readers get their own copy (:func:`cached_row`), so changing what came back
never changes the cache. A transaction that wrote a DocType reads it past the
cache until it commits - its rows are not the other requests' to see yet. A
miss loads in a session of its own: the request's transaction may hold an older
snapshot (MySQL / MariaDB REPEATABLE READ) than the commit that dropped the row.
"""

import copy
import time
from collections import OrderedDict
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import StaticPool

from grunt.cache.bus import fanout
from grunt.db.commit import on_commit
from grunt.db.dialects import dialect_for
from grunt.errors import not_found
from grunt.i18n import _
from grunt.local import _session_ctx, require_engine, require_session
from grunt.metadata.registry import doctype_registry
from grunt.site.manager import current_site
from grunt.store.lookup import store_for

TTL_SECONDS = 300.0
MAX_ENTRIES = 5000  # the least recently read go first

_WROTE = "grunt_cache_wrote"  # session.info: the DocTypes its transaction wrote
_ALL = "*"  # ... or every DocType (forget_cached() of the whole site)

# (site, doctype, name) -> (loaded at, the row or None - not found)
_rows: OrderedDict[tuple[str, str, str], tuple[float, dict[str, Any] | None]] = OrderedDict()
# Bumped by every drop: a load that began before it does not store its (old) row.
_generation = 0


def _key(doctype: str, name: str | None, singleton: bool) -> tuple[str, str, str]:
    # A singleton's one row may be named anything (a hash on some sites).
    return (current_site.get(), doctype, "" if singleton else name or "")


def _wrote(session: AsyncSession | None, doctype: str) -> bool:
    if not isinstance(session, AsyncSession):
        return False
    wrote = session.sync_session.info.get(_WROTE, ())
    return doctype in wrote or _ALL in wrote


async def _load_committed(
    dt: Any, name: str | None, session: AsyncSession
) -> tuple[dict[str, Any] | None, bool]:
    """The latest committed row, not the request transaction's snapshot - and
    whether it may go into the cache.

    Read in a session of its own: a REPEATABLE READ transaction (MySQL /
    MariaDB) may hold an older snapshot than the commit that dropped the row.
    An engine of one shared connection (SQLite in memory) has no other snapshot
    to read. A :attr:`~grunt.db.dialects.base.Dialect.single_writer` backend
    (SQLite) reads through the request's session - a second connection
    deadlocks a write request - and caches the row only from a snapshot that
    is current: one this read starts, or a writer's (it holds the lock)."""
    engine = require_engine()
    if isinstance(engine.pool, StaticPool):
        return await _read(dt, name, session), True
    dialect = dialect_for(engine)
    if not dialect.single_writer:
        async with AsyncSession(engine, expire_on_commit=False) as fresh:
            return await _read(dt, name, fresh), True
    current = not session.in_transaction()
    if not current:
        connection = await session.connection()
        current = await connection.run_sync(dialect.sees_latest_commit)
    return await _read(dt, name, session), current


async def _read(dt: Any, name: str | None, session: AsyncSession) -> dict[str, Any] | None:
    row = await store_for(dt, session).get(name or dt.name, expand=None)
    return dict(row) if row is not None else None


async def _shared_row(doctype: str, name: str | None) -> dict[str, Any]:
    """The cached row itself (callers must not change it) - loaded if missing."""
    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
    singleton = dt.is_singleton
    key = _key(dt.name, name, singleton)
    session = require_session()

    hit = _rows.get(key)
    if _wrote(session, dt.name):
        # Its own uncommitted rows: read in its transaction, never cached.
        row = await _read(dt, name, session)
    elif hit is not None and time.monotonic() - hit[0] < TTL_SECONDS:
        _rows.move_to_end(key)
        row = hit[1]
    else:
        generation = _generation
        row, cacheable = await _load_committed(dt, name, session)
        if cacheable and generation == _generation:
            _rows[key] = (time.monotonic(), row)
            _rows.move_to_end(key)
            while len(_rows) > MAX_ENTRIES:
                _rows.popitem(last=False)

    if row is not None:
        return row
    if singleton:
        return dict.fromkeys(dt.table.columns.keys()) if dt.has_table else {}
    raise not_found(_("Document “%(name)s” not found") % {"name": name or dt.name})


async def cached_row(doctype: str, name: str | None = None) -> dict[str, Any]:
    """A copy of the stored document *name* of *doctype* (a singleton needs no
    name) - from the cache, or loaded into it. Raises 404 if missing; a
    singleton without its row yet reads as every field ``None``."""
    return copy.deepcopy(await _shared_row(doctype, name))


async def cached_value(doctype: str, name: str | None, fieldname: str, default: Any = None) -> Any:
    """One field of :func:`cached_row`, or *default* while it is ``None``
    (``0``, ``False`` and ``""`` are values)."""
    value = (await _shared_row(doctype, name)).get(fieldname)
    if value is None:
        return default
    return copy.deepcopy(value) if isinstance(value, (list, dict)) else value


def _drop(doctype: str | None, name: str | None) -> None:
    global _generation
    _generation += 1
    site = current_site.get()
    if doctype is None:
        stale = [k for k in _rows if k[0] == site]
    elif name is None:
        stale = [k for k in _rows if k[:2] == (site, doctype)]
    else:
        # The singleton key too: a singleton is written under its row's name.
        stale = [(site, doctype, name), (site, doctype, "")]
    for k in stale:
        _rows.pop(k, None)


@fanout
def _drop_everywhere(doctype: str | None = None, name: str | None = None) -> None:
    _drop(doctype, name)


def forget_cached(doctype: str | None = None, name: str | None = None) -> None:
    """Drop the cached document *name* of *doctype* - every one of the DocType
    without a name, the whole site's without a DocType - here now, and in every
    process once the transaction commits.

    The document API and ``grunt.db`` writes call it themselves; call it after
    a raw SQL write.
    """
    session = _session_ctx.get()
    if isinstance(session, AsyncSession) and session.in_transaction():
        wrote = session.sync_session.info.setdefault(_WROTE, set())
        marker = _ALL if doctype is None else doctype
        wrote.add(marker)

        async def committed() -> None:
            wrote.discard(marker)
            _drop(doctype, name)  # a read that slipped in before the commit

        on_commit(committed, session=session)
    _drop_everywhere(doctype, name)


def generation() -> int:
    """Bumped by every drop in this process (its own writes and the other
    processes' through the cache bus): a value derived from cached rows and
    kept elsewhere is stale once this changes."""
    return _generation


def clear_cached() -> None:
    """Forget every cached document of every site in this process (tests)."""
    global _generation
    _generation += 1
    _rows.clear()
