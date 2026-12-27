"""Carrying out a schema plan - ``check`` it against the data, then ``apply`` it.

``check`` looks at the rows before anything changes: a unique index can't go
on duplicate values (:class:`DuplicateDataError` - nothing is applied), a
shorter VARCHAR can't hold values longer than it (that change is left out and
logged). ``apply`` runs each change through the dialect, which knows its
backend's DDL. A type change that needs a table rebuild is applied only when
the caller allows it (``grunt migrate``) - otherwise logged and left for then.
"""

import math
from typing import Any, TypedDict

from sqlalchemy import Column, String, text, update

from grunt.db.dialects import Dialect
from grunt.db.dialects.base import GROUP_SEPARATOR
from grunt.db.schema.changes import (
    AddColumn,
    AddIndex,
    AddUnique,
    AlterType,
    Change,
    CreateTable,
    DropColumn,
    DropIndex,
    DropUnique,
)
from grunt.db.schema.diff import is_varchar_reduction
from grunt.errors import APIError
from grunt.i18n import _
from grunt.log import log


class Duplicate(TypedDict):
    """Rows repeating one value: the value (a tuple for several columns) and
    the names of the rows."""

    value: object
    ids: list[str]


class DuplicateDataError(APIError):
    """A unique index can't be added: rows already share a value.

    ``table``, ``constraint``, ``columns`` - what was to be unique; ``duplicates`` -
    every offending group (:class:`Duplicate`). Over HTTP a 409 ``DUPLICATE_DATA``
    whose one detail is ``{columns, duplicates: [{value, ids: [...]}]}`` - for
    the client to list the records to fix.
    """

    def __init__(
        self,
        table: str,
        constraint: str,
        columns: list[str],
        duplicates: list[Duplicate],
    ) -> None:
        self.table = table
        self.constraint = constraint
        self.columns = columns
        self.duplicates = duplicates
        self.message = self._format()
        super().__init__(
            409,
            "DUPLICATE_DATA",
            self.message,
            details=[
                {
                    "columns": columns,
                    "duplicates": [
                        {"value": _json_value(d["value"]), "ids": d["ids"]} for d in duplicates
                    ],
                }
            ],
        )

    def __str__(self) -> str:
        return self.message

    def _format(self) -> str:
        col_label = ", ".join(self.columns)
        lines = [
            _("Cannot add a unique constraint on “%(field)s”: duplicates found:")
            % {"field": col_label}
        ]
        for dup in self.duplicates:
            lines.append(
                "  • "
                + _("value %(value)s, records: %(ids)s")
                % {"value": repr(dup["value"]), "ids": ", ".join(dup["ids"])}
            )
        lines.append(_("Fix the duplicates and try again."))
        return "\n".join(lines)


def _json_value(value: object) -> object:
    """*value* as JSON - a tuple (several columns) as a list, a date as text."""
    if isinstance(value, tuple):
        return [_json_value(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)  # JSON has no inf / nan
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def _ids(ids: object) -> list[str]:
    """The names a group-concat joined (:data:`GROUP_SEPARATOR`)."""
    return [] if ids is None else [i for i in str(ids).split(GROUP_SEPARATOR) if i]


def _duplicates(
    connection: Any,
    dialect: Dialect,
    change: AddUnique,
    added: dict[str, Any],
    retyped: dict[str, Any],
    converted: dict[str, AlterType] | None = None,
) -> list[Duplicate]:
    """Rows *change* would refuse. *added* - the columns of its table this same
    migrate adds (name -> backfill): they are not in the table yet, so they are
    not queried - a new column holds its backfill in every row, or nothing.
    *retyped* - columns of its table whose type the same migrate changes (name
    -> current type): queried as they are now, before the change. A row is left
    out as the index will leave it out - ``''`` only in a column that is text
    in the new table (``change.text_columns``) - and ``''`` is looked for only
    in a column that holds text now (PostgreSQL refuses ``''`` as a number).
    *converted* - the type changes of *retyped* this migrate carries out: such
    a column is compared as the new type (:meth:`Dialect.retyped_sql`), as the
    index will compare it - ``"1"`` and ``"01"`` turned into a number collide."""
    backfills = {c: added[c] for c in change.columns if c in added}
    if any(v is None or (v == "" and dialect.partial_unique) for v in backfills.values()):
        return []  # empty in every row - the index leaves those out
    existing = [c for c in change.columns if c not in backfills]
    q = dialect.quote
    ids = f"{dialect.group_concat_sql(q(connection, 'name'))} AS ids"
    table = q(connection, change.table.name)
    if existing:
        converted = converted or {}

        def as_indexed(c: str) -> str:
            if c not in converted:
                return q(connection, c)
            alter = converted[c]
            return dialect.retyped_sql(connection, c, alter.current, alter.column.type)

        cols = ", ".join(as_indexed(c) for c in existing)

        def is_text(c: str) -> bool:
            if c not in change.text_columns:
                return False
            return c not in retyped or isinstance(retyped[c], String)

        nonempty = " AND ".join(
            dialect.nonempty_sql(connection, c, text=is_text(c)) for c in existing
        )
        sql = (
            f"SELECT {cols}, {ids} FROM {table} WHERE {nonempty} "
            f"GROUP BY {cols} HAVING COUNT(*) > 1"
        )
    else:  # one static value in every row: duplicates as soon as there are two
        sql = f"SELECT {ids} FROM {table} HAVING COUNT(*) > 1"
    rows = connection.execute(text(sql)).fetchall()

    def value(row: Any) -> object:
        own = iter(row[: len(existing)])
        values = [backfills[c] if c in backfills else next(own) for c in change.columns]
        return values[0] if len(values) == 1 else tuple(values)

    return [{"value": value(row), "ids": _ids(row[len(existing)])} for row in rows]


def _cuts_values(connection: Any, dialect: Dialect, change: AlterType) -> bool:
    """*change* shortens a VARCHAR below the longest value it holds (logged)."""
    if not is_varchar_reduction(change.column.type, change.current):
        return False
    longest = dialect.max_text_length(connection, change.table.name, change.column.name)
    length = getattr(change.column.type, "length", None)
    if length is None or longest <= length:
        return False
    log.warning(
        "schema.skip_varchar_reduction",
        table=change.table.name,
        column=change.column.name,
        current_max=longest,
        new_length=length,
    )
    return True


def _check_kept_keys(dialect: Dialect, changes: list[Change], skipped: list[AlterType]) -> None:
    """A new index over a column whose shortening was *skipped* takes the
    column's current length: refused when that is past the backend's key limit
    (MySQL) - the registry checked the shorter one."""
    limit = dialect.max_key_bytes
    if limit is None or not skipped:
        return
    kept = {(a.table.name, a.column.name): a.current for a in skipped}
    for change in changes:
        if isinstance(change, AddUnique):
            columns = [change.table.c[c] for c in change.columns]
        elif isinstance(change, AddIndex):
            columns = list(change.index.columns)
        else:
            continue
        table = change.table.name
        long = [c.name for c in columns if (table, c.name) in kept]
        if not long:
            continue
        size = dialect.key_bytes(
            [Column(c.name, kept.get((table, c.name), c.type)) for c in columns]
        )
        if size > limit:
            raise APIError(
                422,
                "VALIDATION_ERROR",
                _(
                    "Cannot index %(fields)s: %(long)s holds values longer than its new “Max "
                    "Length”, so it keeps the old one - the key needs %(size)s bytes, this "
                    "database allows %(limit)s. Shorten the values and try again."
                )
                % {
                    "fields": ", ".join(c.name for c in columns),
                    "long": ", ".join(long),
                    "size": size,
                    "limit": limit,
                },
            )


def check(
    connection: Any, dialect: Dialect, changes: list[Change], *, rebuild: bool = False
) -> list[Change]:
    """*changes* that the data allows - raises :class:`DuplicateDataError` for a
    unique index over duplicates; leaves out a VARCHAR shortening that would cut
    stored values (logged). *rebuild* - as for :func:`apply`: whether type
    changes that rebuild the table are carried out, so a unique index over such
    a column compares the new type."""
    added: dict[str, dict[str, Any]] = {}
    retyped: dict[str, dict[str, Any]] = {}
    converted: dict[str, dict[str, AlterType]] = {}
    skipped: list[AlterType] = []
    for change in changes:
        if isinstance(change, AddColumn):
            added.setdefault(change.table.name, {})[change.column.name] = change.backfill
        elif isinstance(change, AlterType):
            retyped.setdefault(change.table.name, {})[change.column.name] = change.current
            if _cuts_values(connection, dialect, change):
                skipped.append(change)
            elif rebuild or not change.rebuild:
                converted.setdefault(change.table.name, {})[change.column.name] = change
    _check_kept_keys(dialect, changes, skipped)
    for change in changes:
        if isinstance(change, AddUnique):
            duplicates = _duplicates(
                connection,
                dialect,
                change,
                added.get(change.table.name, {}),
                retyped.get(change.table.name, {}),
                converted.get(change.table.name, {}),
            )
            if duplicates:
                raise DuplicateDataError(
                    change.table.name, change.name, list(change.columns), duplicates
                )
    return [change for change in changes if not any(change is s for s in skipped)]


def apply(
    connection: Any, dialect: Dialect, changes: list[Change], *, rebuild: bool = False
) -> int:
    """Run *changes* (already checked); returns how many were applied.

    *rebuild* - also apply type changes that rebuild the table (else logged).
    """
    applied = 0
    inline_uniques: dict[str, list[str]] = {}
    rebuilds: dict[str, tuple[Any, list[str]]] = {}
    for change in changes:
        table = change.table.name
        match change:
            case CreateTable():
                change.table.metadata.create_all(connection, tables=[change.table])
            case AddColumn(column=column, backfill=backfill):
                dialect.add_column(connection, table, column)
                if backfill is not None:
                    connection.execute(
                        update(change.table).where(column.is_(None)).values({column.name: backfill})
                    )
            case AlterType(column=column, rebuild=needs_rebuild):
                if needs_rebuild and not rebuild:
                    log.warning(
                        "schema.type_change_deferred",
                        table=table,
                        column=column.name,
                        hint="applied by grunt migrate",
                    )
                    continue
                if needs_rebuild:  # one rebuild per table, after the loop
                    rebuilds.setdefault(table, (change.table, []))[1].append(column.name)
                    continue
                dialect.alter_column_type(connection, table, column)
            case AddUnique(name=name, columns=columns):
                dialect.create_unique(
                    connection, table, name, columns, text_columns=change.text_columns
                )
            case DropUnique(name=name, is_index=is_index):
                if not dialect.drop_unique_index(connection, table, name, is_index=is_index):
                    inline_uniques.setdefault(table, []).append(name)
                    continue
            case AddIndex(index=index):
                index.create(connection)
            case DropIndex(name=name):
                dialect.drop_index(connection, table, name)
            case DropColumn(name=name, indexes=indexes):
                for index_name in indexes:
                    dialect.drop_index(connection, table, index_name)
                dialect.drop_column(connection, table, name)
        log.info("schema.applied", change=change.describe())
        applied += 1
    for desired, columns in rebuilds.values():
        dialect.rebuild_column_types(connection, desired, columns)
        log.info("schema.applied", change=f"rebuild {desired.name} for {', '.join(columns)}")
        applied += len(columns)
    for table, names in inline_uniques.items():
        applied += dialect.drop_inline_unique(connection, table, sorted(names))
    return applied


__all__ = ["DuplicateDataError", "apply", "check"]
