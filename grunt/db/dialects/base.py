"""Base of the concrete dialects - shared defaults and the methods each must define.

There is no "generic" dialect: Grunt always knows which backend it talks to
(``dialect_for`` raises otherwise). The defaults here are the ANSI /
PostgreSQL-like behaviour several backends share: ``lower()`` for sorting,
``ILIKE`` for contains, ``string_agg`` for concatenation.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Collection
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar, Literal, NamedTuple

from sqlalchemy import String, Table, cast, func, literal_column, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.sql.dml import Insert

from grunt.db.dialects.archive import BackupError
from grunt.db.dialects.fulltext import FullText, FullTextSpec
from grunt.i18n import _

#: What :meth:`Dialect.group_concat_sql` joins values with - the ASCII unit
#: separator: unlike a comma, never part of a name.
GROUP_SEPARATOR = "\x1f"

LIKE_ESCAPE = "\\"


def escape_like(term: str) -> str:
    """Escape LIKE wildcards so *term* matches literally."""
    return (
        term.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )


class ConstraintViolation(NamedTuple):
    """What an ``IntegrityError`` broke, told apart from the driver's wording."""

    kind: Literal["not_null", "unique", "foreign_key", "check"]
    table: str | None = None
    columns: tuple[str, ...] = ()
    #: Constraint or index name, when the backend reports one.
    constraint: str | None = None
    #: The primary key was violated, its columns unnamed (MySQL reports only ``PRIMARY``).
    primary_key: bool = False

    @property
    def column(self) -> str | None:
        """The one column involved, ``None`` for none or several."""
        return self.columns[0] if len(self.columns) == 1 else None

    def columns_in(self, table: Any) -> tuple[str, ...]:
        """The columns involved, those of *table*'s primary key when the backend
        named only the key."""
        if self.columns or not self.primary_key:
            return self.columns
        return tuple(c.name for c in table.primary_key.columns)


class DumpEstimate(NamedTuple):
    """What a database dump costs, known before it is made (bytes)."""

    #: What the dump reads - the progress bar's measure (0 - unknown, stage only).
    read: int = 0
    #: Upper bound of the dump file on disk.
    output: int = 0
    #: Extra disk needed only while the dump is made (e.g. an uncompressed copy).
    scratch: int = 0


class Dialect(ABC):
    """What Grunt needs from a database backend beyond SQLAlchemy Core."""

    #: SQLAlchemy backend name (``sqlite``, ``postgresql``, ``mysql``).
    name: ClassVar[str]

    #: ``ALTER COLUMN ... TYPE`` is available (SQLite has none).
    can_alter_column_type = True

    #: Statement that reclaims free space of the *whole* database and must run
    #: in AUTOCOMMIT, or ``None`` when the backend does it by itself.
    vacuum_sql: str | None = None

    #: What :meth:`compaction_command` rewrites - ``"table"`` or ``"database"``.
    compaction_scope: ClassVar[str]

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    #: The database is a local file (no server, no separate databases on it).
    file_based: ClassVar[bool] = False

    #: One writer at a time for the whole database (a file lock). Work inside a
    #: transaction must not wait for a second connection: in a write
    #: transaction that connection would wait for the caller's own lock, and
    #: once the pool runs dry for a connection held by the requests waiting for
    #: that lock. Such a read goes through the caller's own session instead.
    single_writer: ClassVar[bool] = False

    # ── Engine ──────────────────────────────────────────────────────────────

    async def create_database(self, url: Any, name: str, *, replace: bool = False) -> None:
        """Create database *name* on the server *url* points at, unless it exists -
        or, with *replace*, drop it first (connections to it are closed)."""
        raise NotImplementedError(f"“{self.name}” has no server-side databases")

    def resolve_url(self, url: str, base_dir: Path) -> str:
        """Make a site-relative URL absolute (only file-based backends care)."""
        return url

    def engine_kwargs(self) -> dict[str, Any]:
        """Extra ``create_async_engine`` arguments for a site engine."""
        return {}

    def connect_args(self, url: Any) -> dict[str, Any]:
        """Driver connect arguments every engine needs (site, tests, CLI) -
        e.g. a UTC session. *url* tells the driver."""
        return {}

    def setup_engine(self, engine: AsyncEngine) -> None:
        """Connection-level setup of a site engine (listeners, session settings)."""
        self.setup_transactions(engine)
        self.attach_functions(engine)

    def setup_transactions(self, engine: AsyncEngine) -> None:
        """Transaction handling every engine needs (site and tests alike) -
        e.g. SQLite's explicit ``BEGIN`` instead of the driver's implicit one."""
        return None  # the driver's own transactions are right by default

    def attach_functions(self, engine: AsyncEngine) -> None:
        """Register Grunt's SQL functions on every connection (backends that need it)."""
        return None  # nothing to register by default

    # ── Expressions ─────────────────────────────────────────────────────────

    def text_sort(self, col: Any) -> Any:
        """Sort key of a text column: case ignored, then Unicode code point order -
        the same on every backend and in memory (no language-specific rules)."""
        return func.lower(col)

    def exact(self, col: Any) -> Any:
        """*col* compared by code points, whatever the database's collation - for
        a deterministic tie-breaker (``abc`` vs ``ABC``) the same on every backend."""
        return col

    def sort_key(self, col: Any) -> Any:
        """What *col* sorts by - :meth:`text_sort` for text, the column otherwise."""
        return self.text_sort(col) if isinstance(col.type, String) else col

    def order_by(self, expr: Any, *, descending: bool = False) -> list[Any]:
        """ORDER BY clauses for *expr*: empty (NULL) values last, both ways."""
        return [(expr.desc() if descending else expr.asc()).nulls_last()]

    def sort(self, col: Any, *, descending: bool = False) -> list[Any]:
        """ORDER BY clauses sorting by *col* - :meth:`sort_key` + :meth:`order_by`."""
        return self.order_by(self.sort_key(col), descending=descending)

    def like_contains(self, col: Any, term: str) -> Any:
        """Case-insensitive ``col`` contains ``term``."""
        return col.ilike(f"%{escape_like(term)}%", escape=LIKE_ESCAPE)

    @abstractmethod
    def upsert(self, table: Table, row: dict[str, Any], key: list[str]) -> Insert:
        """INSERT of *row* that updates the other columns when *key* already exists."""

    @abstractmethod
    def fulltext(self, spec: FullTextSpec) -> FullText:
        """The backend's native full-text engine over *spec* (see ``fulltext.py``)."""

    def calendar_date(self, column: Any) -> Any:
        """The calendar day of a date or datetime *column* (UTC - see :meth:`connect_args`)."""
        return func.date(column)

    @abstractmethod
    def date_bucket(self, column: Any, bucket: str) -> Any:
        """Label *column* with its day / month / quarter / year (``2026-Q4``)."""

    @abstractmethod
    def days_between(self, end: Any, start: Any) -> Any:
        """Days from *start* to *end* (dates or datetimes; fractional for times,
        negative when *end* is earlier) - a report's ``days(end, start)``."""

    def group_concat_sql(self, expr: str) -> str:
        """Raw-SQL aggregate joining *expr* values with :data:`GROUP_SEPARATOR` -
        a character no name holds (a name may hold a comma)."""
        return f"string_agg(CAST({expr} AS TEXT), chr(31))"

    # ── Schema (sync connection, inside ``run_sync``) ───────────────────────
    # The DDL of grunt.db.schema's changes; identifiers quoted the backend's way.

    @staticmethod
    def quote(connection: Any, name: str) -> str:
        return connection.dialect.identifier_preparer.quote(name)

    def add_column(self, connection: Any, table_name: str, column: Any) -> None:
        """Add *column* as NULL - the table may already have rows."""
        q = self.quote
        col_type = column.type.compile(connection.dialect)
        connection.execute(
            text(
                f"ALTER TABLE {q(connection, table_name)} "
                f"ADD COLUMN {q(connection, column.name)} {col_type} NULL"
            )
        )

    def alter_column_type(self, connection: Any, table_name: str, column: Any) -> None:
        """Change *column*'s type in place (``can_alter_column_type`` backends)."""
        q = self.quote
        col_type = column.type.compile(connection.dialect)
        connection.execute(
            text(
                f"ALTER TABLE {q(connection, table_name)} "
                f"ALTER COLUMN {q(connection, column.name)} TYPE {col_type}"
            )
        )

    def same_column_type(self, desired: Any, current: Any, sa_dialect: Any) -> bool:
        """Whether a column of the reflected *current* type already stores the
        *desired* one - no change to plan (:func:`grunt.db.schema.diff`)."""
        from grunt.db.schema.diff import type_changed

        return not type_changed(desired, current, sa_dialect)

    def max_text_length(self, connection: Any, table_name: str, column: str) -> int:
        """The longest stored value of the text *column* (0 when all are NULL)."""
        q = self.quote
        result = connection.execute(
            text(
                f"SELECT MAX(char_length({q(connection, column)})) FROM {q(connection, table_name)}"
                f" WHERE {q(connection, column)} IS NOT NULL"
            )
        ).scalar()
        return int(result or 0)

    def nonempty_sql(self, connection: Any, column: str, *, text: bool = True) -> str:
        """SQL true when *column* holds a value: not NULL, and - a *text*
        column - not ``''`` (PostgreSQL refuses ``''`` as a number or a date)."""
        col = self.quote(connection, column)
        return f"({col} IS NOT NULL AND {col} != '')" if text else f"({col} IS NOT NULL)"

    def retyped_sql(self, connection: Any, column: str, current: Any, desired: Any) -> str:
        """SQL for the value *column* (now of type *current*) will hold once a
        migrate gives it the type *desired* - what a unique index over it will
        compare: ``"1"`` and ``"01"`` turned into a number are one value.
        Here an explicit cast, as an in-place ALTER converts - but not from text
        to text: a cast to a shorter VARCHAR cuts values the ALTER refuses,
        and two values sharing a start would look like duplicates."""
        if isinstance(current, String) and isinstance(desired, String):
            return self.quote(connection, column)
        expr = cast(literal_column(self.quote(connection, column)), desired)
        return str(expr.compile(dialect=connection.dialect))

    #: A unique index leaves a row with ``''`` in a text column out (a partial
    #: index) - not on MySQL, where only NULL is left out.
    partial_unique: ClassVar[bool] = True

    #: The most bytes the key of an index may take - ``None``: no limit a
    #: Grunt column reaches.
    max_key_bytes: ClassVar[int | None] = None

    def unindexable(self, columns: Collection[Any]) -> list[str]:
        """The names of *columns* this backend cannot put in a plain index key.
        SQLite and PostgreSQL index every column type Grunt makes."""
        return []

    def key_bytes(self, columns: Collection[Any]) -> int:
        """Bytes an index key over *columns* takes - counted where
        :attr:`max_key_bytes` is set."""
        return 0

    def create_unique(
        self,
        connection: Any,
        table_name: str,
        name: str,
        columns: tuple[str, ...],
        *,
        text_columns: Collection[str] | None = None,
    ) -> None:
        """A unique index on *columns* that leaves a row with an empty value
        out: NULL, or ``''`` in one of *text_columns* (``None`` - all of them)."""
        q = self.quote
        cols = ", ".join(q(connection, c) for c in columns)
        nonempty = " AND ".join(
            self.nonempty_sql(connection, c, text=text_columns is None or c in text_columns)
            for c in columns
        )
        connection.execute(
            text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {q(connection, name)} "
                f"ON {q(connection, table_name)} ({cols}) WHERE {nonempty}"
            )
        )

    def drop_index(self, connection: Any, table_name: str, name: str) -> None:
        connection.execute(text(f"DROP INDEX IF EXISTS {self.quote(connection, name)}"))

    def drop_column(self, connection: Any, table_name: str, name: str) -> None:
        q = self.quote
        connection.execute(
            text(f"ALTER TABLE {q(connection, table_name)} DROP COLUMN {q(connection, name)}")
        )

    def drop_unique_index(
        self, connection: Any, table_name: str, name: str, *, is_index: bool
    ) -> bool:
        """Drop the unique index/constraint *name*; ``False`` - needs a table rebuild.

        Tried as an index first, then as a constraint - each in a savepoint, so a
        failed attempt does not abort the surrounding transaction (PostgreSQL).
        """
        q = self.quote
        try:
            with connection.begin_nested():
                self.drop_index(connection, table_name, name)
        except Exception:
            with connection.begin_nested():
                connection.execute(
                    text(
                        f"ALTER TABLE {q(connection, table_name)} "
                        f"DROP CONSTRAINT IF EXISTS {q(connection, name)}"
                    )
                )
        return True

    async def empty_tables(self, conn: Any, names: list[str]) -> None:
        """Delete every row of the tables *names* - their schema stays (tests)."""
        quote = conn.dialect.identifier_preparer.quote
        for name in names:
            await conn.execute(text(f"DELETE FROM {quote(name)}"))

    def rebuild_column_types(self, connection: Any, table: Any, columns: list[str]) -> None:
        """Give *columns* of *table* their compiled types by rebuilding the table
        (backends that can't ALTER a column's type)."""
        raise NotImplementedError(f"{type(self).__name__} alters column types in place")

    def drop_inline_unique(self, connection: Any, table_name: str, names: list[str]) -> int:
        """Drop unique constraints declared inside CREATE TABLE (rebuild-only backends)."""
        return 0

    # ── Statement timeout ───────────────────────────────────────────────────

    @asynccontextmanager
    async def statement_timeout(self, session: Any, seconds: float | None) -> AsyncGenerator[None]:
        """Abort a statement *session* runs inside the block once it has taken
        *seconds* (``None`` / ``0`` - no limit); :meth:`is_timeout` tells the
        error. For reads: a write interrupted this way may take the transaction
        with it."""
        yield  # a backend that can't: no limit

    def sees_latest_commit(self, connection: Any) -> bool:
        """Whether the open transaction on *connection* (sync) sees every commit
        made so far - and no other can commit before it ends. Asked only of a
        :attr:`single_writer` backend, before trusting its snapshot."""
        return False

    def is_timeout(self, exc: BaseException) -> bool:
        """*exc* is a statement aborted by :meth:`statement_timeout`."""
        return False

    def is_locked(self, exc: BaseException) -> bool:
        """*exc* is a statement that gave up waiting for a lock another
        connection holds - it may succeed once that is released."""
        return False

    # ── Errors ──────────────────────────────────────────────────────────────

    @abstractmethod
    def integrity_violation(self, exc: Exception) -> ConstraintViolation | None:
        """What *exc* (an ``IntegrityError`` or the driver's own) violated; ``None`` - unknown."""

    # ── Maintenance ─────────────────────────────────────────────────────────

    async def server_version(self, session: Any) -> str:
        return str((await session.execute(text("select version()"))).scalar())

    async def database_size(self, session: Any) -> int | None:
        """Bytes the database takes, ``None`` when unknown."""
        return None

    async def routine_maintenance(self, engine: AsyncEngine) -> list[str]:
        """Nightly upkeep that keeps the database online and is cheap: planner
        statistics, freed pages back to the OS. Returns what ran - nothing when
        the backend does it by itself (PostgreSQL's autovacuum / autoanalyze)."""
        return []

    @abstractmethod
    def compaction_command(self, quoted_table: str) -> str:
        """Statement that compacts a table (runs in AUTOCOMMIT), see :attr:`compaction_scope`."""

    def compaction_footprint(self, conn: Any, table_name: str) -> int | None:
        """Bytes a compaction can shrink, in the scope :meth:`compaction` reports."""
        return None

    def table_storage(self, conn: Any, table_name: str) -> dict[str, Any]:
        """On-disk size of a table: ``table_bytes``, ``index_bytes``, ``total_bytes``,
        ``reclaimable_bytes``, ``reclaim_scope``, ``size_supported`` - best effort."""
        return {}

    # ── Backups (orchestrated by ``grunt.backups``) ─────────────────────────

    #: File suffix of a database dump in a backup set; ``None`` - not supported.
    dump_suffix: ClassVar[str | None] = None

    def dump_estimate(self, url: Any) -> DumpEstimate:
        """Sizes of a dump of the database at *url* (see :class:`DumpEstimate`)."""
        return DumpEstimate()

    def dump(self, url: Any, dest: Path, level: int, progress: Any) -> None:
        """Write a consistent dump of the database at *url* to *dest*.

        *level* - zstd compression level; *progress* - a ``grunt.progress.Progress``
        advanced in :attr:`DumpEstimate.read` bytes. Raises ``BackupError``.
        """
        raise BackupError(_("Backups of %(backend)s are not supported") % {"backend": self.name})

    def restore_dump(self, url: Any, src: Path, aside: Path, progress: Any = None) -> None:
        """Replace the database at *url* with the dump *src*. The server must be stopped.

        Whatever the backend can move away (a database file) goes to *aside*.
        *progress* - a ``grunt.progress.Progress``: its stages, and bytes of *src* read.
        """
        raise BackupError(_("Restoring %(backend)s is not supported") % {"backend": self.name})
