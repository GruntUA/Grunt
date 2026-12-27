"""DocTypes stored in one table (``table_name``) define the columns they share
the same way.

Each DocType's schema sync compares its own column types with the table, so
two that disagree would alter the column back and forth, and the narrower one
could refuse values the other allows.

A save is refused (:meth:`~grunt.metadata.registry.DocTypeRegistry.register`,
``update``), as are an app's files (:func:`grunt.apps.conflicts.ensure_shared_columns_agree`).
``grunt migrate`` reports a conflict the site already stores.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations

from sqlalchemy import MetaData
from sqlalchemy.dialects import postgresql

from grunt.metadata.compiler import build_table, get_table_name
from grunt.metadata.doctype import DocType

# Types are compared as PostgreSQL writes them, whatever the site runs on:
# SQLite ignores a length, but the same DocTypes may be installed elsewhere.
_DIALECT = postgresql.dialect()


@dataclass(frozen=True)
class SharedColumnConflict:
    """*column* of *table* is *type* in *doctype* and *other_type* in *other*."""

    table: str
    column: str
    doctype: str
    type: str
    other: str
    other_type: str

    def __str__(self) -> str:
        return (
            f"{self.table}.{self.column}: {self.type} in {self.doctype},"
            f" {self.other_type} in {self.other}"
        )


def table_of(dt: DocType) -> str:
    """The name of *dt*'s table."""
    return dt.table_name or get_table_name(dt.module, dt.name)


def shared_column_conflicts(doctypes: Iterable[DocType]) -> list[SharedColumnConflict]:
    """The columns that two of *doctypes* on one table define differently."""
    by_table: dict[str, list[DocType]] = {}
    for dt in doctypes:
        if dt.has_table:
            by_table.setdefault(table_of(dt), []).append(dt)

    conflicts = []
    for table, sharing in sorted(by_table.items()):
        if len(sharing) < 2:
            continue
        columns = {dt.name: column_types(dt) for dt in sharing}
        for a, b in combinations(sorted(columns), 2):
            conflicts += [
                SharedColumnConflict(table, column, a, columns[a][column], b, columns[b][column])
                for column in sorted(columns[a].keys() & columns[b].keys())
                if columns[a][column] != columns[b][column]
            ]
    return conflicts


def column_types(dt: DocType) -> dict[str, str]:
    """The type of each column of *dt*'s table, as compared."""
    table = build_table(dt, MetaData())
    return {c.name: c.type.compile(_DIALECT) for c in table.columns}
