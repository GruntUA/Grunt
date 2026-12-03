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
) -> dict[str, Any] | None:
    """The latest committed row, not the request transaction's snapshot: read in
    a session of its own.

    SQLite reads it through the request's session: a second connection there
    deadlocks - a write request holds the write lock (``BEGIN IMMEDIATE``) that
    the second connection's ``BEGIN IMMEDIATE`` waits for, and under load it
    waits for a free pooled connection while the requests holding them wait for
    that write lock. The request's own snapshot is current there: a writer's
    from its ``BEGIN IMMEDIATE``, a reader's from its first read moments ago."""
    engine = require_engine()
    if isinstance(engine.pool, StaticPool) or engine.dialect.name == "sqlite":
        row = await store_for(dt, session).get(name or dt.name, expand=None)
    else:
        async with AsyncSession(engine, expire_on_commit=False) as fresh:
            row = await store_for(dt, fresh).get(name or dt.name, expand=None)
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
        row = await store_for(dt, session).get(name or dt.name, expand=None)
    elif hit is not None and time.monotonic() - hit[0] < TTL_SECONDS:
        _rows.move_to_end(key)
        row = hit[1]
    else:
        generation = _generation
        row = await _load_committed(dt, name, session)
        if generation == _generation:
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


def clear_cached() -> None:
    """Forget every cached document of every site in this process (tests)."""
    global _generation
    _generation += 1
    _rows.clear()
