"""SQLite - the default backend of a site (``sites/<site>/grunt.db``)."""

import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import AsyncGenerator
from compression import zstd
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path
from typing import Any

from sqlalchemy import Integer, MetaData, String, Table, bindparam, cast, event, func, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.sql.dml import Insert

from grunt.db.dialects.archive import BackupError, CountingReader, NoProgress, zstd_options
from grunt.db.dialects.base import (
    LIKE_ESCAPE,
    ConstraintViolation,
    Dialect,
    DumpEstimate,
    escape_like,
)
from grunt.db.dialects.fulltext import FullText, FullTextSpec, SqliteFts5
from grunt.db.write_intent import begin_statement
from grunt.i18n import _
from grunt.log import log

# "NOT NULL constraint failed: t.c", "UNIQUE constraint failed: t.a, t.b"
_SQLITE_COLUMNS_FAILED = re.compile(
    r"(NOT NULL|UNIQUE) constraint failed:\s*([\w.]+(?:,\s*[\w.]+)*)"
)
_SQLITE_CHECK_FAILED = re.compile(r"CHECK constraint failed:\s*(\w+)")


def _unicode_lower(s: Any) -> Any:
    return s.lower() if isinstance(s, str) else s


def register_sqlite_functions(dbapi_conn: Any) -> None:
    """Register Grunt's SQL functions on a raw SQLite connection.

    * ``lower()`` - overrides SQLite's ASCII-only built-in with a
      Unicode-aware version so that ILIKE (which compiles to
      ``lower(x) LIKE lower(y)``) and sorting (``Dialect.text_sort``) work for
      Cyrillic and other non-ASCII text the way they do on PostgreSQL.

    Every SQLite engine - site engines and test engines alike - must have
    these, otherwise search behaves differently under test.
    """
    dbapi_conn.create_function("lower", 1, _unicode_lower, deterministic=True)


_CHECK_STEP = 1000  # pages between two progress reports of a check


def _quick_check(path: Path, progress: Any) -> str:
    """``PRAGMA quick_check`` of a database file nobody else uses: "ok" or the first
    problem found. *progress* advances by the file's size.

    The check walks every table and index in key order - on a file bigger than
    the cache that is a random 4 KB read per page. Reading the file through once
    first (sequential, so many times faster) leaves it in the OS cache, and
    memory-mapping it lets the check use that cache directly.
    """
    with path.open("rb", buffering=0) as f:
        while f.read(1024 * 1024):
            progress.advance(0)  # a cancelled task stops here
    size = path.stat().st_size
    with closing(sqlite3.connect(path)) as conn:
        base = progress.done
        page_size = 0
        checked = 0
        stopped: list[Exception] = []

        def step() -> int:
            # quick_check starts with one instruction that walks every tree and
            # counts a step per page (not per VM instruction). Only then it goes
            # over the rows of the tables: their number is unknown, but the pages
            # are cached by now - the bar waits, full, for that shorter part.
            nonlocal checked
            checked = min(checked + _CHECK_STEP * page_size, size)
            try:
                progress.set(done=base + checked)
            except Exception as exc:  # cancelled: sqlite3 would swallow it
                stopped.append(exc)
                return 1
            return 0

        try:
            conn.execute(f"PRAGMA mmap_size={size}")
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            conn.set_progress_handler(step, _CHECK_STEP)
            result = conn.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            if stopped:
                raise stopped[0] from None
            return str(exc)  # too damaged to be checked: a header, the schema
    progress.set(done=base + size)
    return result


def _storage(declared: str) -> str:
    """TEXT, BLOB or NUMBER - the INTEGER, REAL and NUMERIC affinities store a
    value the same way as far as comparing and sorting go."""
    affinity = _affinity(declared)
    return affinity if affinity in ("TEXT", "BLOB") else "NUMBER"


def _affinity(declared: str) -> str:
    """The type affinity SQLite gives a column declared as *declared*
    (https://www.sqlite.org/datatype3.html#determination_of_column_affinity)."""
    t = declared.upper()
    if "INT" in t:
        return "INTEGER"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in t or not t.strip():
        return "BLOB"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


#: VM steps between deadline checks of :meth:`SqliteDialect.statement_timeout`.
_PROGRESS_STEPS = 10_000


# Connection.info: the open transaction began with BEGIN IMMEDIATE.
_HOLDS_WRITE_LOCK = "grunt_sqlite_write_lock"


class SqliteDialect(Dialect):
    name = "sqlite"
    file_based = True
    can_alter_column_type = False
    vacuum_sql = "VACUUM"
    compaction_scope = "database"  # VACUUM rewrites the whole file, not one table
    single_writer = True

    # ── Engine ──────────────────────────────────────────────────────────────

    def resolve_url(self, url: str, base_dir: Path) -> str:
        # "sqlite+aiosqlite:///./grunt.db" -> "sqlite+aiosqlite:////abs/site/grunt.db"
        if "///." not in url:
            return url
        driver, _, rel_path = url.partition("///")
        return f"{driver}///{(base_dir / rel_path).resolve()}"

    def engine_kwargs(self) -> dict[str, Any]:
        # A real (small) pool instead of NullPool: NullPool opens a brand
        # new aiosqlite connection - a new background thread plus the
        # connect-time PRAGMAs below - on every single checkout, which
        # showed up as tens of ms hiding inside the profiler's "BEGIN"
        # span on every request. WAL mode lets several connections read
        # concurrently, and connect_args timeout is SQLite's busy_timeout
        # for the rare writer/writer contention, so pooling is safe here.
        return {"pool_size": 5, "max_overflow": 5, "connect_args": {"timeout": 30}}

    def setup_engine(self, engine: AsyncEngine) -> None:
        self.setup_transactions(engine)
        # Always, whatever the settings below do: without them lower() is
        # ASCII-only and searches silently miss Cyrillic text.
        self.attach_functions(engine)

        @event.listens_for(engine.sync_engine, "connect")
        def _on_connect(dbapi_conn: Any, _connection_record: Any) -> None:
            cursor = dbapi_conn.cursor()
            try:
                # Each setting on its own: one that fails must not take the
                # rest along. None of them may wait for the write lock - a
                # connection opens while another one writes, and would sit
                # there for the whole busy timeout.
                with suppress(Exception):
                    # Freed pages can go back to the OS (lazily, by the nightly
                    # incremental_vacuum - no full-file rewrite). Before
                    # journal_mode: switching to WAL writes the file header,
                    # after which auto_vacuum only changes with a full VACUUM
                    # - so only for a database not in WAL yet (a new one).
                    # Setting it takes the write lock, reading it does not.
                    cursor.execute("PRAGMA journal_mode")
                    if cursor.fetchone()[0] != "wal":
                        cursor.execute("PRAGMA auto_vacuum=INCREMENTAL")
                for pragma in (
                    "journal_mode=WAL",
                    "synchronous=NORMAL",
                    # The default page cache is 2 MB per connection - a database
                    # of hundreds of MB then rereads hot pages from the disk.
                    # 32 MB per connection, plus the file memory-mapped (that
                    # cache is the OS's, shared by every connection and worker
                    # process).
                    "cache_size=-32768",
                    "mmap_size=268435456",
                    "temp_store=MEMORY",
                ):
                    with suppress(Exception):
                        cursor.execute(f"PRAGMA {pragma}")
                        cursor.fetchall()
                # Planner statistics for tables that have none or have changed a
                # lot (bounded work) - without them the planner guesses between
                # indexes. The nightly routine_maintenance keeps them fresh.
                # It writes them: while another connection writes, it gives up
                # at once (busy timeout 0) - the next connection catches up.
                with suppress(Exception):
                    cursor.execute("PRAGMA busy_timeout")
                    busy_timeout = int(cursor.fetchone()[0])
                    cursor.execute("PRAGMA busy_timeout=0")
                    try:
                        with suppress(Exception):
                            cursor.execute("PRAGMA optimize=0x10002")
                            cursor.fetchall()
                    finally:
                        cursor.execute(f"PRAGMA busy_timeout={busy_timeout}")
            finally:
                cursor.close()

    def setup_transactions(self, engine: AsyncEngine) -> None:
        @event.listens_for(engine.sync_engine, "connect")
        def _on_connect(dbapi_conn: Any, _connection_record: Any) -> None:
            # Hand transaction control fully to SQLAlchemy: pysqlite/aiosqlite's
            # own implicit BEGIN/COMMIT heuristics otherwise race with
            # SAVEPOINT (session.begin_nested()) boundaries, causing stray
            # implicit commits (and, under WAL, real fsync stalls) exactly
            # at nested-transaction points. A SAVEPOINT that opens the
            # transaction would itself start it, and its RELEASE commit it.
            dbapi_conn.isolation_level = None

        @event.listens_for(engine.sync_engine, "begin")
        def _on_begin(conn: Any) -> None:
            # An AUTOCOMMIT connection (VACUUM, which cannot run in a
            # transaction) still fires "begin" - but must not open one.
            if conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
                return
            # IMMEDIATE for work that will write - see grunt/db/write_intent.py.
            statement = begin_statement()
            conn.info[_HOLDS_WRITE_LOCK] = statement == "BEGIN IMMEDIATE"
            conn.exec_driver_sql(statement)

    def sees_latest_commit(self, connection: Any) -> bool:
        # BEGIN IMMEDIATE took the write lock: nothing was committed after its
        # snapshot, nothing can be until it ends. A deferred BEGIN's snapshot is
        # from its first read - another connection may have committed since.
        return bool(connection.info.get(_HOLDS_WRITE_LOCK))

    def attach_functions(self, engine: AsyncEngine) -> None:
        @event.listens_for(engine.sync_engine, "connect")
        def _on_connect(dbapi_conn: Any, _connection_record: Any) -> None:
            register_sqlite_functions(dbapi_conn)

    # ── Expressions ─────────────────────────────────────────────────────────

    def like_contains(self, col: Any, term: str) -> Any:
        # ILIKE compiles to ``lower(col) LIKE lower(?)`` and Grunt overrides
        # ``lower()`` with a Python function (SQLite's own is ASCII-only), which
        # costs a Python call per row. For an ASCII-only term the native LIKE is
        # already case-insensitive *and* correct - a non-ASCII character in the
        # column can never equal an ASCII pattern character - so the common
        # searches for codes, numbers and e-mails stay in C.
        if term.isascii():
            return col.like(f"%{escape_like(term)}%", escape=LIKE_ESCAPE)
        return super().like_contains(col, term)

    def upsert(self, table: Table, row: dict[str, Any], key: list[str]) -> Insert:
        stmt = sqlite_insert(table).values(**row)
        return stmt.on_conflict_do_update(
            index_elements=key, set_={k: v for k, v in row.items() if k not in key}
        )

    def fulltext(self, spec: FullTextSpec) -> FullText:
        return SqliteFts5(spec)

    def date_bucket(self, column: Any, bucket: str) -> Any:
        if bucket == "quarter":
            quarter = (cast(func.strftime("%m", column), Integer) + 2) // 3
            return func.strftime("%Y", column).op("||")("-Q").op("||")(cast(quarter, String))
        fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}
        return func.strftime(fmt[bucket], column)

    def days_between(self, end: Any, start: Any) -> Any:
        return func.julianday(end) - func.julianday(start)

    def group_concat_sql(self, expr: str) -> str:
        return f"GROUP_CONCAT({expr}, char(31))"

    def same_column_type(self, desired: Any, current: Any, sa_dialect: Any) -> bool:
        """SQLite stores by type affinity, not by the declared type: VARCHAR(140)
        and TEXT are both TEXT (the length is not enforced); FLOAT, DOUBLE and
        NUMERIC(18, 2) all keep a fraction as an 8-byte REAL. What changes how
        values compare and sort is text against number - only that rebuilds
        the table."""
        return _storage(desired.compile(sa_dialect)) == _storage(str(current))

    def max_text_length(self, connection: Any, table_name: str, column: str) -> int:
        q = self.quote
        result = connection.execute(
            text(
                f"SELECT MAX(length({q(connection, column)})) FROM {q(connection, table_name)}"
                f" WHERE {q(connection, column)} IS NOT NULL"
            )
        ).scalar()
        return int(result or 0)

    def retyped_sql(self, connection: Any, column: str, current: Any, desired: Any) -> str:
        """The value as the table rebuild stores it - by the new column's
        affinity, not by CAST: ``'01'`` into a number column becomes ``1``, but
        ``'abc'`` stays ``'abc'`` (CAST would make it ``0``, as ``'xyz'``)."""
        col = self.quote(connection, column)
        affinity = _affinity(desired.compile(connection.dialect))
        if affinity == "TEXT":
            return f"CAST({col} AS TEXT)"
        if affinity == "BLOB":
            return col
        # A text that reads as a number compares equal to its NUMERIC cast
        # (the comparison applies NUMERIC affinity to it) - stored as that
        # number; REAL affinity keeps it as a double, where long integers merge.
        number = f"CAST({col} AS NUMERIC)"
        stored = f"CAST({col} AS REAL)" if affinity == "REAL" else number
        return f"(CASE WHEN {col} = {number} THEN {stored} ELSE {col} END)"

    # ── Schema ──────────────────────────────────────────────────────────────

    def drop_unique_index(
        self, connection: Any, table_name: str, name: str, *, is_index: bool
    ) -> bool:
        if not is_index:
            # Declared inline in CREATE TABLE - DROP INDEX can't reach it.
            return False
        self.drop_index(connection, table_name, name)
        return True

    def rebuild_column_types(self, connection: Any, table: Any, columns: list[str]) -> None:
        """Give *columns* their compiled types: SQLite can't ALTER a type, so the
        table is rebuilt - as the database has it (every column, even one no field
        defines any more), with only those types changed; rows copied over (SQLite
        converts by the new column's affinity), indexes and triggers recreated.
        In a savepoint - on a failure nothing changes."""
        name = table.name
        actual = Table(name, MetaData(), autoload_with=connection)
        tmp_name = f"{name}__rebuild"
        tmp = actual.to_metadata(MetaData(), name=tmp_name)
        tmp.indexes.clear()  # the originals come back by their own SQL below
        for column in columns:
            tmp.c[column].type = table.c[column].type
        extras = (
            connection.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE tbl_name = :t "
                    "AND type IN ('index', 'trigger') AND sql IS NOT NULL"
                ),
                {"t": name},
            )
            .scalars()
            .all()
        )
        q = self.quote
        cols = ", ".join(q(connection, c.name) for c in actual.columns)
        with connection.begin_nested():
            tmp.create(connection)
            connection.execute(
                text(
                    f"INSERT INTO {q(connection, tmp_name)} ({cols}) "
                    f"SELECT {cols} FROM {q(connection, name)}"
                )
            )
            connection.execute(text(f"DROP TABLE {q(connection, name)}"))
            connection.execute(
                text(f"ALTER TABLE {q(connection, tmp_name)} RENAME TO {q(connection, name)}")
            )
            for statement in extras:
                connection.execute(text(statement))
        log.info("schema.table_rebuilt", table=name, columns=columns)

    def drop_inline_unique(self, connection: Any, table_name: str, names: list[str]) -> int:
        """Drop named constraints declared inside SQLite's CREATE TABLE.

        SQLite has no ``DROP CONSTRAINT``: the table is rebuilt from its own stored
        ``CREATE TABLE`` minus those clauses (so every column, type and the other
        constraints stay as they are), rows copied over, indexes and triggers
        recreated. Done in a savepoint - on any failure nothing changes and the
        constraint is reported instead.
        """
        sql = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"),
            {"t": table_name},
        ).scalar_one()
        for name in names:
            clause = re.compile(rf',\s*CONSTRAINT\s+"?{re.escape(name)}"?\s+UNIQUE\s*\([^)]*\)')
            sql, found = clause.subn("", sql)
            if not found:
                for n in names:
                    log.warning(
                        "compiler.unique_inline_not_dropped", table=table_name, constraint=n
                    )
                return 0

        tmp = f"{table_name}__rebuild"
        create_tmp = re.sub(
            rf'^CREATE TABLE\s+"?{re.escape(table_name)}"?', f'CREATE TABLE "{tmp}"', sql, count=1
        )
        extras = (
            connection.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE tbl_name = :t "
                    "AND type IN ('index', 'trigger') AND sql IS NOT NULL"
                ),
                {"t": table_name},
            )
            .scalars()
            .all()
        )
        try:
            with connection.begin_nested():
                connection.execute(text(create_tmp))
                connection.execute(text(f'INSERT INTO "{tmp}" SELECT * FROM "{table_name}"'))
                connection.execute(text(f'DROP TABLE "{table_name}"'))
                connection.execute(text(f'ALTER TABLE "{tmp}" RENAME TO "{table_name}"'))
                for statement in extras:
                    connection.execute(text(statement))
        except Exception as exc:
            for name in names:
                log.warning(
                    "compiler.unique_inline_not_dropped",
                    table=table_name,
                    constraint=name,
                    error=str(exc),
                )
            return 0
        for name in names:
            log.info("compiler.unique_dropped", table=table_name, constraint=name, rebuilt=True)
        return len(names)

    # ── Errors ──────────────────────────────────────────────────────────────

    def integrity_violation(self, exc: Exception) -> ConstraintViolation | None:
        message = str(getattr(exc, "orig", None) or exc)
        if m := _SQLITE_COLUMNS_FAILED.search(message):
            qualified = [c.strip() for c in m.group(2).split(",") if c.strip()]
            table = qualified[0].rpartition(".")[0] or None
            columns = tuple(c.rpartition(".")[2] for c in qualified)
            kind = "not_null" if m.group(1) == "NOT NULL" else "unique"
            return ConstraintViolation(kind, table, columns)
        if "FOREIGN KEY constraint failed" in message:
            return ConstraintViolation("foreign_key")
        if m := _SQLITE_CHECK_FAILED.search(message):
            return ConstraintViolation("check", constraint=m.group(1))
        return None

    # ── Statement timeout ───────────────────────────────────────────────────

    @asynccontextmanager
    async def statement_timeout(self, session: Any, seconds: float | None) -> AsyncGenerator[None]:
        if not seconds:
            yield
            return
        # The progress handler runs on the driver's thread every N VM steps;
        # a true return interrupts the statement ("interrupted"). The deadline
        # restarts with every statement - a limit per statement, as PostgreSQL's.
        conn = await session.connection()
        raw = (await conn.get_raw_connection()).driver_connection
        deadline = [time.monotonic() + seconds]

        def restart(*_: Any) -> None:
            deadline[0] = time.monotonic() + seconds

        event.listen(conn.sync_connection, "before_cursor_execute", restart)
        try:
            # Inside the try: a cancellation during this await still removes it.
            await raw.set_progress_handler(lambda: time.monotonic() > deadline[0], _PROGRESS_STEPS)
            yield
        finally:
            event.remove(conn.sync_connection, "before_cursor_execute", restart)
            await raw.set_progress_handler(None, _PROGRESS_STEPS)

    def is_timeout(self, exc: BaseException) -> bool:
        orig = getattr(exc, "orig", None) or exc
        return isinstance(orig, sqlite3.OperationalError) and "interrupted" in str(orig)

    def is_locked(self, exc: BaseException) -> bool:
        orig = getattr(exc, "orig", None) or exc
        if not isinstance(orig, sqlite3.OperationalError):
            return False
        # The primary result code (the low byte): SQLITE_BUSY / SQLITE_LOCKED.
        code = getattr(orig, "sqlite_errorcode", None)
        if code is not None:
            return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        return "locked" in str(orig)

    # ── Maintenance ─────────────────────────────────────────────────────────

    async def server_version(self, session: Any) -> str:
        return str((await session.execute(text("select sqlite_version()"))).scalar())

    async def routine_maintenance(self, engine: AsyncEngine) -> list[str]:
        # optimize - ANALYZE of what changed enough since the last run (bounded
        # by analysis_limit, so cheap); incremental_vacuum - the pages that
        # auto_vacuum=INCREMENTAL only marks free, back to the file system. On
        # the driver's own cursor and read to the end: incremental_vacuum frees
        # one page per step, and SQLAlchemy steps a row-less PRAGMA only once.
        statements = ["PRAGMA optimize", "PRAGMA incremental_vacuum"]
        async with engine.connect() as conn:
            raw = (await conn.get_raw_connection()).driver_connection
            assert raw is not None  # a checked-out connection
            for sql in statements:
                cursor = await raw.execute(sql)
                await cursor.fetchall()
                await cursor.close()
        return statements

    async def database_size(self, session: Any) -> int | None:
        path = session.bind.url.database
        return Path(path).stat().st_size if path and Path(path).exists() else None

    def compaction_command(self, quoted_table: str) -> str:
        return "VACUUM"

    def compaction_footprint(self, conn: Any, table_name: str) -> int | None:
        page_count = int(conn.execute(text("PRAGMA page_count")).scalar() or 0)
        page_size = int(conn.execute(text("PRAGMA page_size")).scalar() or 0)
        return page_count * page_size

    def table_storage(self, conn: Any, table_name: str) -> dict[str, Any]:
        # Needs the ``dbstat`` virtual table (usually compiled in)
        try:
            page_size = int(conn.execute(text("PRAGMA page_size")).scalar() or 0)
            idx_names = [
                r[0]
                for r in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t"),
                    {"t": table_name},
                )
            ]
            rows = conn.execute(
                text(
                    "SELECT name, SUM(pgsize) FROM dbstat WHERE name IN :names GROUP BY name"
                ).bindparams(bindparam("names", expanding=True)),
                {"names": [table_name, *idx_names]},
            ).all()
            by_name = {r[0]: int(r[1] or 0) for r in rows}
            tbytes = by_name.get(table_name, 0)
            ibytes = sum(by_name.get(n, 0) for n in idx_names)
            freelist = int(conn.execute(text("PRAGMA freelist_count")).scalar() or 0)
        except Exception:
            log.debug("table_info.dbstat_unavailable", table=table_name)
            return {}
        return {
            "table_bytes": tbytes,
            "index_bytes": ibytes,
            "total_bytes": tbytes + ibytes,
            "size_supported": True,
            # VACUUM works on the whole database file, not one table
            "reclaimable_bytes": freelist * page_size,
            "reclaim_scope": "database",
        }

    # ── Backups ─────────────────────────────────────────────────────────────

    dump_suffix = ".sqlite.zst"

    @staticmethod
    def _db_path(url: Any) -> Path:
        if not url.database:  # in-memory SQLite - no file to back up or restore
            raise BackupError(_("The SQLite database has no file to back up"))
        return Path(url.database)

    def dump_estimate(self, url: Any) -> DumpEstimate:
        # The snapshot's size: pages still in the WAL are not in the file's own.
        with closing(sqlite3.connect(self._db_path(url))) as conn:
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            size = pages * conn.execute("PRAGMA page_size").fetchone()[0]
        # read three times (snapshot, checking it, compressing it); the snapshot
        # lives uncompressed next to the set while it is being compressed
        return DumpEstimate(read=3 * size, output=size, scratch=size)

    def dump(self, url: Any, dest: Path, level: int, progress: Any) -> None:
        """An online snapshot through SQLite's backup API (consistent under WAL,
        unlike copying the file), checked with ``PRAGMA quick_check``, zstd-compressed."""
        db_path = self._db_path(url)
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".", suffix=".part") as tmp:
            snapshot = Path(tmp) / "snapshot.sqlite"
            base = progress.done
            # closing(): sqlite3's own context manager commits, it doesn't close
            with (
                closing(sqlite3.connect(db_path)) as src,
                closing(sqlite3.connect(snapshot)) as dst,
            ):
                page_size = src.execute("PRAGMA page_size").fetchone()[0]

                def copied(_status: int, remaining: int, total: int) -> None:
                    progress.set(done=base + (total - remaining) * page_size)

                progress.set(stage=_("Copying the database"))
                # One step: a write from another connection between steps restarts
                # the copy from scratch, so on a busy site a stepped backup never
                # ends. Under WAL a single step is one read transaction - writers
                # keep working and the snapshot is consistent.
                src.backup(dst, progress=copied)
            size = snapshot.stat().st_size
            progress.set(done=base + size, stage=_("Checking the database copy"))
            result = _quick_check(snapshot, progress)
            if result != "ok":
                raise BackupError(
                    _("The database snapshot is corrupted: %(result)s") % {"result": result}
                )
            progress.set(done=base + 2 * size, stage=_("Compressing the database"))
            with (
                snapshot.open("rb") as fin,
                zstd.open(dest, "wb", options=zstd_options(level)) as fout,
            ):
                while chunk := fin.read(1024 * 1024):
                    fout.write(chunk)
                    progress.advance(len(chunk))

    def restore_dump(self, url: Any, src: Path, aside: Path, progress: Any = None) -> None:
        progress = progress or NoProgress()
        db_path = self._db_path(url)
        restored = aside / "restored.sqlite"
        try:
            progress.set(stage=_("Unpacking the database"))
            with (
                src.open("rb") as raw,
                zstd.open(CountingReader(raw, progress), "rb") as fin,
                restored.open("wb") as fout,
            ):
                shutil.copyfileobj(fin, fout, length=1024 * 1024)
            progress.set(stage=_("Checking the database copy"))
            with closing(sqlite3.connect(restored)) as check:
                result = check.execute("PRAGMA quick_check").fetchone()[0]
        except (zstd.ZstdError, sqlite3.DatabaseError) as exc:
            result = str(exc)
        if result != "ok":
            raise BackupError(
                _("The database backup is corrupted: %(result)s") % {"result": result}
            )

        # The live database (and its WAL) goes aside; on any failure it comes back.
        moved: list[tuple[Path, Path]] = []
        try:
            for suffix in ("", "-wal", "-shm"):
                current = Path(f"{db_path}{suffix}")
                if current.exists():
                    shutil.move(current, aside / current.name)
                    moved.append((aside / current.name, current))
            shutil.move(restored, db_path)
        except OSError as exc:
            try:
                for kept, original in reversed(moved):
                    shutil.move(kept, original)
            except OSError:
                raise BackupError(
                    _(
                        "The restore failed and the database could not be put back: "
                        "it is in %(aside)s"
                    )
                    % {"aside": str(aside)}
                ) from exc
            raise BackupError(
                _("The restore failed, the database was left as it was: %(error)s")
                % {"error": str(exc)}
            ) from exc
