"""Full-text index over one table - the backend's native engine behind one interface.

A :class:`FullTextSpec` names the indexed table and its columns: a unique
``key``, a ``title`` (hits there rank first), a secondary ``label`` (e.g. the
document id) and the ``content``. ``Dialect.fulltext(spec)`` returns the
engine for that backend:

* **SQLite** - a companion FTS5 table ``<name>_fts`` (unicode61 tokenizer,
  2/3-char prefix indexes, bm25 ranking). Its ``rowid`` is a stable 64-bit
  hash of the key, so it survives ``VACUUM`` and needs no triggers; the
  caller keeps it in step through :meth:`FullText.write` / :meth:`FullText.delete`.
  If FTS5 is unavailable on an engine, :meth:`FullText.match` returns ``None``.
  When the FTS table is out of step with the indexed table, :meth:`FullText.ensure`
  only notes it; :meth:`FullText.backfill` fills it in short transactions while
  searches already use what is there, and :meth:`FullText.backfill_progress`
  tells how far it got.
* **PostgreSQL** - GIN ``tsvector`` index, prefix ``tsquery``, ``ts_rank``.
* **MySQL** - native ``FULLTEXT`` in boolean mode.

All engines get the same query semantics (see :mod:`grunt.search.tokens`):
every term must match, each as a word *prefix*. ``match()`` returns ``None``
when the engine can't serve the query (nothing to tokenize, engine
unavailable) - the caller then falls back to a ``LIKE`` search.
"""

import asyncio
import fcntl
import hashlib
import os
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    Select,
    Table,
    bindparam,
    column,
    func,
    literal_column,
    select,
    table,
    text,
)
from sqlalchemy.ext.asyncio import AsyncEngine

from grunt.db.write_intent import write_intent
from grunt.log import log
from grunt.search.tokens import fts5_query, mysql_boolean_query, tsquery


@dataclass(frozen=True)
class FullTextSpec:
    """Which table and columns a full-text index covers."""

    #: Base name for the engine's own objects (FTS table, indexes).
    name: str
    table: Table
    key: str
    title: str
    label: str
    content: str


class FullText(ABC):
    """Native full-text engine of one backend over a :class:`FullTextSpec`."""

    def __init__(self, spec: FullTextSpec) -> None:
        self.spec = spec

    @property
    def t(self) -> Table:
        return self.spec.table

    @abstractmethod
    async def ensure(self, engine: AsyncEngine) -> None:
        """Create the engine's indexes/tables if missing (idempotent). Quick:
        an index that needs filling is left to :meth:`backfill`."""

    async def backfill(self, engine: AsyncEngine) -> None:
        """Fill in what :meth:`ensure` found missing - for engines with a side table."""
        return None  # the index lives on the table itself

    async def backfill_progress(self, session: Any) -> tuple[int, int] | None:
        """(rows indexed, rows in all) while a backfill is under way, else ``None``."""
        return None  # the index lives on the table itself

    @abstractmethod
    def match(self, session: Any, base: Select, q: str) -> Select | None:
        """*base* (a select from the table) narrowed to *q* and ranked; ``None`` - fall back."""

    async def write(self, session: Any, rows: list[Mapping[str, Any]]) -> None:
        """Index *rows* (already upserted into the table) - for engines with a side table."""
        return None  # the index lives on the table itself

    async def delete(self, session: Any, keys: list[str]) -> None:
        """Drop *keys* from the index - for engines with a side table."""
        return None  # the index lives on the table itself

    async def clear(self, session: Any) -> None:
        """Empty the index - for engines with a side table."""
        return None  # the index lives on the table itself

    async def drop(self, engine: AsyncEngine) -> None:
        """Remove the engine's own objects (side tables) - indexes go with the table."""
        return None


# ── SQLite FTS5 ─────────────────────────────────────────────────────────────


def fts_rowid(key: str) -> int:
    """Stable signed 64-bit rowid for an index entry (VACUUM-proof, unlike rowid)."""
    digest = hashlib.blake2b(key.encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _fts_title(title: str | None, label: str | None) -> str:
    """Text for the FTS ``title`` column: title plus the label when they differ."""
    title = title or ""
    label = label or ""
    return title if not label or label == title else f"{title} {label}"


_CHUNK = 500
#: Seconds between tries for the backfill lock another process holds.
_LOCK_POLL = 2.0
#: Seconds the backfill rests between chunks. A writer waiting for SQLite's
#: write lock retries on a backoff that reaches 100 ms, so without a gap this
#: long the next chunk takes the lock again before it gets a turn.
_PAUSE = 0.1
#: Log backfill progress every this many chunks.
_PROGRESS_EVERY = 20


@asynccontextmanager
async def _file_lock(path: str | None) -> AsyncGenerator[None]:
    """Hold an exclusive lock on *path* (none for an in-memory database),
    waiting for another process that holds it without blocking the loop."""
    if not path:
        yield
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(_LOCK_POLL)
        yield
    finally:
        os.close(fd)  # releases the lock


class SqliteFts5(FullText):
    def __init__(self, spec: FullTextSpec) -> None:
        super().__init__(spec)
        self.fts_name = f"{spec.name}_fts"
        #: Engine URLs where the FTS5 table could not be created.
        self._unavailable: set[str] = set()
        #: Engine URLs whose FTS5 table is out of step until :meth:`backfill` runs.
        self._stale: set[str] = set()
        f, k = self.fts_name, spec.key
        # The FTS column carries the key under its own name, so a table made
        # by an earlier version (same layout) keeps working.
        self._insert = text(
            f"INSERT INTO {f} (rowid, {k}, title, content) VALUES (:rowid, :key, :title, :content)"
        )
        self._delete = text(f"DELETE FROM {f} WHERE rowid IN :rowids").bindparams(
            bindparam("rowids", expanding=True)
        )
        self._present = text(f"SELECT rowid FROM {f} WHERE rowid IN :rowids").bindparams(
            bindparam("rowids", expanding=True)
        )
        self._fts_first = text(f"SELECT rowid, {k} FROM {f} ORDER BY rowid LIMIT :n")
        self._fts_next = text(
            f"SELECT rowid, {k} FROM {f} WHERE rowid > :last ORDER BY rowid LIMIT :n"
        )

    @staticmethod
    def _url(bind: Any) -> str:
        bind = getattr(bind, "bind", None) or bind
        return str(getattr(bind, "url", ""))

    def _available(self, bind: Any) -> bool:
        return self._url(bind) not in self._unavailable

    async def _counts(self, conn: Any) -> tuple[int, int]:
        """(FTS rows, indexed-table rows)."""
        fts = (await conn.execute(text(f"SELECT count(*) FROM {self.fts_name}"))).scalar_one()
        base = (await conn.execute(select(func.count()).select_from(self.t))).scalar_one()
        return fts, base

    async def ensure(self, engine: AsyncEngine) -> None:
        """Create the FTS5 table and note whether it is out of step - the
        filling itself is :meth:`backfill`'s, so startup does not wait for it."""
        url = str(engine.url)
        try:
            async with engine.begin() as conn:
                # remove_diacritics 0: keep й/ї/є distinct from и/і/е for Ukrainian.
                await conn.execute(
                    text(
                        f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.fts_name} USING fts5("
                        f"{self.spec.key} UNINDEXED, title, content, "
                        "tokenize = 'unicode61 remove_diacritics 0', prefix = '2 3')"
                    )
                )
                fts_count, base_count = await self._counts(conn)
            self._unavailable.discard(url)
        except Exception as e:
            self._unavailable.add(url)
            log.warning("search_index.fts_unavailable", error=str(e))
            return
        if fts_count != base_count:
            self._stale.add(url)
            log.info("search_index.fts_out_of_step", rows=base_count, fts=fts_count)
        else:
            self._stale.discard(url)

    async def backfill(self, engine: AsyncEngine) -> None:
        """Bring the FTS5 table in step with the indexed table: add the rows
        it lacks, drop the ones it has extra.

        Each chunk is its own short write transaction, so the site keeps
        working (and writing - documents saved meanwhile index themselves) while
        it runs, and an interrupted run keeps what it did: the next one only
        reads the keys of rows already there. One process at a time - a lock
        file next to the database; a process that waited for it finds the work
        done and only rechecks the counts.
        """
        url = str(engine.url)
        if url not in self._stale or url in self._unavailable:
            return
        async with _file_lock(self._lock_path(engine)):
            async with engine.connect() as conn:
                fts_count, base_count = await self._counts(conn)
            if fts_count != base_count:
                started = time.monotonic()
                log.info("search_index.fts_backfill_started", rows=base_count, fts=fts_count)
                added = await self._add_missing(engine, base_count)
                async with engine.connect() as conn:
                    fts_count, base_count = await self._counts(conn)
                removed = await self._drop_extra(engine) if fts_count > base_count else 0
                log.info(
                    "search_index.fts_backfilled",
                    rows=base_count,
                    added=added,
                    removed=removed,
                    seconds=round(time.monotonic() - started, 1),
                )
        self._stale.discard(url)

    async def backfill_progress(self, session: Any) -> tuple[int, int] | None:
        """Counted from the tables, so it shows the progress of whichever
        process holds the backfill lock."""
        if self._url(session) not in self._stale:
            return None
        fts_count, base_count = await self._counts(session)
        if fts_count == base_count:
            return None  # done - this process notices once it gets the lock
        return min(fts_count, base_count), base_count

    @staticmethod
    def _lock_path(engine: AsyncEngine) -> str | None:
        """The backfill lock file, next to the database (none in memory)."""
        database = engine.url.database
        return f"{database}-fts.lock" if database and database != ":memory:" else None

    async def _add_missing(self, engine: AsyncEngine, total: int) -> int:
        """Index every row of the table the FTS table lacks. Returns the count."""
        s, t = self.spec, self.t
        key = t.c[s.key]
        keys = select(key).order_by(key).limit(_CHUNK)
        full = select(key, t.c[s.title], t.c[s.label], t.c[s.content])
        last: str | None = None
        added = done = chunks = 0
        while True:
            # BEGIN IMMEDIATE: read and write under one write lock, so a
            # document saved by another connection can't slip in between.
            with write_intent():
                async with engine.begin() as conn:
                    page = keys if last is None else keys.where(key > last)
                    chunk = list((await conn.execute(page)).scalars())
                    if not chunk:
                        break
                    last = chunk[-1]
                    rowids = {fts_rowid(k): k for k in chunk}
                    present = set(
                        (await conn.execute(self._present, {"rowids": list(rowids)})).scalars()
                    )
                    missing = [k for r, k in rowids.items() if r not in present]
                    if missing:
                        rows = (await conn.execute(full.where(key.in_(missing)))).mappings()
                        await conn.execute(self._insert, [self._params(r) for r in rows])
                        added += len(missing)
            done += len(chunk)
            chunks += 1
            if chunks % _PROGRESS_EVERY == 0:
                log.info("search_index.fts_backfill_progress", done=done, rows=total, added=added)
            await asyncio.sleep(_PAUSE)  # let the site's writes in between chunks
        return added

    async def _drop_extra(self, engine: AsyncEngine) -> int:
        """Delete FTS rows whose key the table no longer has. Returns the count."""
        key = self.t.c[self.spec.key]
        last: int | None = None
        removed = 0
        while True:
            with write_intent():
                async with engine.begin() as conn:
                    stmt, params = (
                        (self._fts_first, {"n": _CHUNK})
                        if last is None
                        else (self._fts_next, {"last": last, "n": _CHUNK})
                    )
                    page = (await conn.execute(stmt, params)).all()
                    if not page:
                        break
                    last = page[-1][0]
                    keys = [k for _, k in page]
                    known = set((await conn.execute(select(key).where(key.in_(keys)))).scalars())
                    extra = [r for r, k in page if k not in known]
                    if extra:
                        await conn.execute(self._delete, {"rowids": extra})
                        removed += len(extra)
            await asyncio.sleep(_PAUSE)
        return removed

    def _params(self, row: Mapping[Any, Any]) -> dict[str, Any]:
        s = self.spec
        return {
            "rowid": fts_rowid(row[s.key]),
            "key": row[s.key],
            "title": _fts_title(row.get(s.title), row.get(s.label)),
            "content": row.get(s.content) or "",
        }

    async def drop(self, engine: AsyncEngine) -> None:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP TABLE IF EXISTS {self.fts_name}"))

    async def write(self, session: Any, rows: list[Mapping[str, Any]]) -> None:
        if not rows or not self._available(session):
            return
        await self.delete(session, [r[self.spec.key] for r in rows])
        await session.execute(self._insert, [self._params(r) for r in rows])

    async def delete(self, session: Any, keys: list[str]) -> None:
        if keys and self._available(session):
            await session.execute(self._delete, {"rowids": [fts_rowid(k) for k in keys]})

    async def clear(self, session: Any) -> None:
        if self._available(session):
            await session.execute(text(f"DELETE FROM {self.fts_name}"))

    def match(self, session: Any, base: Select, q: str) -> Select | None:
        query = fts5_query(q)
        if query is None or not self._available(session):
            return None
        f = self.fts_name
        fts = table(f, column(self.spec.key))
        # bm25 weights per column: key (unindexed), title ×10, content ×1.
        return (
            base.join_from(self.t, fts, fts.c[self.spec.key] == self.t.c[self.spec.key])
            .where(text(f"{f} MATCH :fts_match").bindparams(fts_match=query))
            .order_by(text(f"bm25({f}, 0.0, 10.0, 1.0)"))
        )


# ── PostgreSQL tsvector ─────────────────────────────────────────────────────


class PostgresTsvector(FullText):
    """GIN ``tsvector`` index. Hyphens are turned into spaces before parsing:
    PostgreSQL's parser reads ``УН-2024-001`` as ``ун``, ``-2024``, ``-001``
    (signed numbers), so a search for ``2024`` would miss it. FTS5 splits on
    the hyphen anyway - both backends find the same documents."""

    #: Bumped whenever the indexed expression changes - the old index is dropped.
    _INDEX_VERSION = 2

    def _vector(self, col: str) -> Any:
        # Must match the GIN index expression exactly for the index to be used -
        # the constants as SQL literals, not bound parameters: asyncpg prepares
        # statements, and a generic plan can't match "$1" against the index.
        return func.to_tsvector(
            literal_column("'simple'::regconfig"),
            func.translate(
                func.coalesce(self.t.c[col], literal_column("''")),
                literal_column("'-'"),
                literal_column("' '"),
            ),
        )

    async def ensure(self, engine: AsyncEngine) -> None:
        """Build the GIN index ``CONCURRENTLY``; rebuild one left invalid by a failed build.

        A failed ``CREATE INDEX CONCURRENTLY`` leaves an invalid index behind, and
        ``IF NOT EXISTS`` would then skip it forever. An index being built right now
        is invalid too - so builds take an advisory lock: whoever holds it is building,
        and an invalid index found while holding it is a leftover to drop.
        """
        name = self.spec.name
        index = f"{name}_idx_ts{self._INDEX_VERSION}"
        # CONCURRENTLY cannot run inside a transaction block
        async with engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            lock = text("SELECT pg_try_advisory_lock(hashtext(:key))").bindparams(key=index)
            if not await conn.scalar(lock):
                return  # another process is building it
            try:
                for old in range(1, self._INDEX_VERSION):
                    suffix = "" if old == 1 else str(old)
                    await conn.execute(
                        text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}_idx_ts{suffix}")
                    )
                valid = await conn.scalar(
                    text(
                        "SELECT i.indisvalid FROM pg_index i "
                        "JOIN pg_class c ON c.oid = i.indexrelid "
                        "WHERE c.relname = :index AND pg_table_is_visible(c.oid)"
                    ).bindparams(index=index)
                )
                if valid is False:
                    await conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {index}"))
                await conn.execute(
                    text(
                        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index} "
                        f"ON \"{self.t.name}\" USING GIN (to_tsvector('simple', "
                        f"translate(coalesce({self.spec.content}, ''), '-', ' ')))"
                    )
                )
            finally:
                # pooled connections outlive the call - the session lock must go
                await conn.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:key))").bindparams(key=index)
                )

    def match(self, session: Any, base: Select, q: str) -> Select | None:
        pg_query = tsquery(q)
        if pg_query is None:
            return None
        # Prefix tsquery built from word characters only.
        ts_query = func.to_tsquery("simple", pg_query)
        content = self._vector(self.spec.content)
        title_hit = self._vector(self.spec.title).op("@@")(ts_query)
        return base.where(content.op("@@")(ts_query)).order_by(
            title_hit.desc(), func.ts_rank(content, ts_query).desc()
        )


# ── MySQL FULLTEXT ──────────────────────────────────────────────────────────


class MysqlFulltext(FullText):
    def _columns(self) -> Iterable[str]:
        s = self.spec
        return (s.content, s.title, s.label)

    async def ensure(self, engine: AsyncEngine) -> None:
        cols = ", ".join(self._columns())
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    f"ALTER TABLE {self.t.name} "
                    f"ADD FULLTEXT IF NOT EXISTS {self.spec.name}_idx_ft ({cols})"
                )
            )

    def match(self, session: Any, base: Select, q: str) -> Select | None:
        my_query = mysql_boolean_query(q)
        if my_query is None:
            return None
        # The query is a bound parameter, never interpolated into the SQL -
        # and it only carries word characters plus our own +, * and "
        # operators (see grunt.search.tokens.mysql_boolean_query).
        match_expr = func.match(*(self.t.c[c] for c in self._columns())).op("AGAINST")(
            text("(:search_q IN BOOLEAN MODE)").bindparams(search_q=my_query)
        )
        return base.where(match_expr).order_by(match_expr.desc())
