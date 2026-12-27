"""MySQL / MariaDB."""

import re
from collections.abc import AsyncGenerator, Collection
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    Float,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Table,
    Text,
    Time,
    TypeDecorator,
    cast,
    func,
    literal,
    literal_column,
    text,
)
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.sql.dml import Insert

from grunt.db.dialects.base import GROUP_SEPARATOR, ConstraintViolation, Dialect
from grunt.db.dialects.fulltext import FullText, FullTextSpec, MysqlFulltext

# error code -> kind; "Column 'x' cannot be null", "Duplicate entry 'v' for key 't.uq_t_x'"
_MYSQL_KINDS = {1048: "not_null", 1062: "unique", 1451: "foreign_key", 1452: "foreign_key"}
_MYSQL_NULL_COLUMN = re.compile(r"Column '([^']+)' cannot be null")
_MYSQL_DUP_KEY = re.compile(r"for key '([^']+)'")

# bytes in an index key, by column type (the first match wins); others take 8
_KEY_BYTES: tuple[tuple[type, int], ...] = (
    (Boolean, 1),
    (SmallInteger, 2),
    (BigInteger, 8),
    (Integer, 4),
    (Date, 3),
    (Time, 3),  # plain TIME - a Time field has no fractional seconds
)

# DECIMAL packs each 9 digits in 4 bytes; leftover digits (index) take these
_DECIMAL_LEFTOVER = (0, 1, 1, 2, 2, 3, 3, 4, 4)


def _decimal_bytes(precision: int, scale: int) -> int:
    """Bytes of a ``DECIMAL(precision, scale)`` - the integer and the fraction
    digits are packed apart."""

    def digits(n: int) -> int:
        return n // 9 * 4 + _DECIMAL_LEFTOVER[n % 9]

    return digits(precision - scale) + digits(scale)


def _key_part_bytes(t: Any) -> int:
    """Bytes a column of type *t* takes in an index key (utf8mb4)."""
    if isinstance(t, TypeDecorator):  # CheckBool, IsoDate, UtcDateTime ...
        t = t.impl_instance
    if isinstance(t, String):
        return (t.length or 0) * 4  # up to 4 bytes a character
    if isinstance(t, Numeric) and not isinstance(t, Float) and t.precision:
        return _decimal_bytes(t.precision, t.scale or 0)
    return next((n for kind, n in _KEY_BYTES if isinstance(t, kind)), 8)


#: The longest GROUP_CONCAT result (``group_concat_max_len``).
_GROUP_CONCAT_BYTES = 16 * 1024 * 1024

_SIZE_SQL = (
    "SELECT data_length, index_length, data_free FROM information_schema.tables "
    "WHERE table_schema = DATABASE() AND table_name = :t"
)


class MysqlDialect(Dialect):
    name = "mysql"

    async def create_database(self, url: Any, name: str, *, replace: bool = False) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                quoted = conn.dialect.identifier_preparer.quote(name)
                if replace:
                    await conn.execute(text(f"DROP DATABASE IF EXISTS {quoted}"))
                await conn.execute(
                    text(f"CREATE DATABASE IF NOT EXISTS {quoted} CHARACTER SET utf8mb4")
                )
        finally:
            await engine.dispose()

    compaction_scope = "table"

    def engine_kwargs(self) -> dict[str, Any]:
        return {
            "pool_size": 20,
            "max_overflow": 10,
            "connect_args": {
                "charset": "utf8mb4",
                # MySQL cuts a GROUP_CONCAT at 1024 bytes without an error: the
                # list of duplicate records would end in the middle of a name.
                "init_command": f"SET SESSION group_concat_max_len = {_GROUP_CONCAT_BYTES}",
            },
        }

    def upsert(self, table: Table, row: dict[str, Any], key: list[str]) -> Insert:
        stmt = mysql_insert(table).values(**row)
        return stmt.on_duplicate_key_update(**{k: v for k, v in row.items() if k not in key})

    def fulltext(self, spec: FullTextSpec) -> FullText:
        return MysqlFulltext(spec)

    def date_bucket(self, column: Any, bucket: str) -> Any:
        if bucket == "quarter":
            return func.concat(func.year(column), literal("-Q"), cast(func.quarter(column), String))
        fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}
        return func.date_format(column, fmt[bucket])

    def days_between(self, end: Any, start: Any) -> Any:
        return func.timestampdiff(literal_column("SECOND"), start, end) / 86400

    def exact(self, col: Any) -> Any:
        return col.collate("utf8mb4_bin") if isinstance(col.type, String) else col

    def text_sort(self, col: Any) -> Any:
        # The default utf8mb4 collations order linguistically - compare code points
        return func.lower(col).collate("utf8mb4_bin")

    def order_by(self, expr: Any, *, descending: bool = False) -> list[Any]:
        # No NULLS LAST in MySQL: sort on "is it NULL" first
        return [expr.is_(None).asc(), expr.desc() if descending else expr.asc()]

    # ── Schema ──────────────────────────────────────────────────────────────

    def alter_column_type(self, connection: Any, table_name: str, column: Any) -> None:
        q = self.quote
        col_type = column.type.compile(connection.dialect)
        connection.execute(
            text(
                f"ALTER TABLE {q(connection, table_name)} "
                f"MODIFY COLUMN {q(connection, column.name)} {col_type} NULL"
            )
        )

    #: No partial indexes (:meth:`create_unique`)
    partial_unique = False

    #: InnoDB with DYNAMIC rows (the default since MySQL 5.7) and the default
    #: 16 KiB pages - a server set to smaller pages allows less, and still
    #: refuses such an index at the schema sync.
    max_key_bytes = 3072

    def unindexable(self, columns: Collection[Any]) -> list[str]:
        """TEXT and BLOB take part in a key only by a prefix, JSON not at all -
        a unique index over a prefix would refuse values that differ past it."""

        def keyable(t: Any) -> bool:
            if isinstance(t, TypeDecorator):
                t = t.impl_instance
            if isinstance(t, (Text, JSON, LargeBinary)):
                return False
            return not isinstance(t, String) or bool(t.length)

        return [c.name for c in columns if not keyable(c.type)]

    def key_bytes(self, columns: Collection[Any]) -> int:
        """The bytes of each key part (:func:`_key_part_bytes`), added up."""
        return sum(_key_part_bytes(c.type) for c in columns)

    def create_unique(
        self,
        connection: Any,
        table_name: str,
        name: str,
        columns: tuple[str, ...],
        *,
        text_columns: Collection[str] | None = None,
    ) -> None:
        """MySQL has no partial indexes: a plain unique index. Many NULLs pass it,
        but two empty strings collide - a unique field stores a cleared value as
        NULL (``DocField.coerce``)."""
        q = self.quote
        cols = ", ".join(q(connection, c) for c in columns)
        connection.execute(
            text(
                f"CREATE UNIQUE INDEX {q(connection, name)} ON {q(connection, table_name)} ({cols})"
            )
        )

    def retyped_sql(self, connection: Any, column: str, current: Any, desired: Any) -> str:
        """Into an integer MODIFY rounds (``'1.8'`` -> ``2``), CAST AS SIGNED
        cuts the fraction (``1``): rounded here, through an exact DECIMAL - a
        double would merge long numbers that stay apart. With the most decimals
        MySQL has: fewer would round ``1.49999999996`` up to ``1.5`` first."""
        if isinstance(desired, Integer) and not isinstance(current, Integer):
            col = self.quote(connection, column)
            return f"CAST(ROUND(CAST({col} AS DECIMAL(65, 30))) AS SIGNED)"
        return super().retyped_sql(connection, column, current, desired)

    def nonempty_sql(self, connection: Any, column: str, *, text: bool = True) -> str:
        """Only NULL is empty here: the unique index is not partial, so ``''``
        is a value it compares - the duplicate check must see those rows too."""
        return f"({self.quote(connection, column)} IS NOT NULL)"

    def drop_index(self, connection: Any, table_name: str, name: str) -> None:
        q = self.quote
        connection.execute(text(f"DROP INDEX {q(connection, name)} ON {q(connection, table_name)}"))

    def drop_unique_index(
        self, connection: Any, table_name: str, name: str, *, is_index: bool
    ) -> bool:
        """A unique constraint is an index here - one way to drop both. Without a
        savepoint: DDL commits the transaction, the savepoint gone with it."""
        self.drop_index(connection, table_name, name)
        return True

    def group_concat_sql(self, expr: str) -> str:
        return f"GROUP_CONCAT({expr} SEPARATOR '{GROUP_SEPARATOR}')"

    def compaction_command(self, quoted_table: str) -> str:
        return f"OPTIMIZE TABLE {quoted_table}"

    def compaction_footprint(self, conn: Any, table_name: str) -> int | None:
        row = conn.execute(text(_SIZE_SQL), {"t": table_name}).first()
        return int((row[0] or 0) + (row[1] or 0)) if row else 0

    def table_storage(self, conn: Any, table_name: str) -> dict[str, Any]:
        row = conn.execute(text(_SIZE_SQL), {"t": table_name}).first()
        if not row:
            return {}
        return {
            "table_bytes": int(row[0] or 0),
            "index_bytes": int(row[1] or 0),
            "total_bytes": int((row[0] or 0) + (row[1] or 0)),
            "reclaimable_bytes": int(row[2] or 0),
            "reclaim_scope": "table",
            "size_supported": True,
        }

    # ── Statement timeout ───────────────────────────────────────────────────

    @asynccontextmanager
    async def statement_timeout(self, session: Any, seconds: float | None) -> AsyncGenerator[None]:
        if not seconds:
            yield
            return
        # MySQL's max_execution_time limits SELECT only - what reports run.
        await session.execute(
            text(f"SET SESSION max_execution_time = {max(1, int(seconds * 1000))}")
        )
        try:
            yield
        finally:
            await session.execute(text("SET SESSION max_execution_time = DEFAULT"))

    def is_timeout(self, exc: BaseException) -> bool:
        args = getattr(getattr(exc, "orig", None) or exc, "args", ())
        return bool(args) and args[0] == 3024  # ER_QUERY_TIMEOUT

    def is_locked(self, exc: BaseException) -> bool:
        args = getattr(getattr(exc, "orig", None) or exc, "args", ())
        return bool(args) and args[0] == 1205  # ER_LOCK_WAIT_TIMEOUT

    # ── Errors ──────────────────────────────────────────────────────────────

    def integrity_violation(self, exc: Exception) -> ConstraintViolation | None:
        orig = getattr(exc, "orig", None) or exc
        args = getattr(orig, "args", ())
        kind = _MYSQL_KINDS.get(args[0]) if args and isinstance(args[0], int) else None
        if kind is None:
            return None
        message = str(args[1]) if len(args) > 1 else str(orig)
        if kind == "not_null":
            m = _MYSQL_NULL_COLUMN.search(message)
            return ConstraintViolation(kind, columns=(m.group(1),) if m else ())
        if kind == "unique" and (m := _MYSQL_DUP_KEY.search(message)):
            table, _, key = m.group(1).rpartition(".")  # MySQL 8: "table.key"
            return ConstraintViolation(
                kind, table or None, constraint=key, primary_key=key == "PRIMARY"
            )
        return ConstraintViolation(kind)  # type: ignore[arg-type]
