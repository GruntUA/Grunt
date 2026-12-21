"""Query predicates on a SQL statement - the one way filters and row-level
permissions reach a ``WHERE``.

``filter_expr`` turns a filter dict into an expression for a table (an
unknown column is a 422, MultiLink fields through the DocType's meta); ``where`` ANDs
an expression onto a statement, loading the table of every DocType a
``Linked`` node reads. Permissions come in as an expression too
(``grunt.permissions.query.read_predicate``) - ANDed like any filter, so there
is no separate step a read path could forget.
"""

from collections.abc import Collection
from typing import Any

from sqlalchemy import ColumnElement, Table

from grunt.errors import unprocessable
from grunt.local import session_user, stamp_user
from grunt.metadata.registry import doctype_registry
from grunt.query.compile_sql import to_sql
from grunt.query.nodes import TRUE, Expr, linked_doctypes
from grunt.query.parse import parse_filters


def filter_expr(
    filters: str | dict[str, Any] | None,
    columns: Collection[str],
    meta: Any = None,
    *,
    user: str | None = None,
) -> Expr:
    """*filters* (a dict, or a bare string - the ``name``) as an expression on
    rows with *columns* (``meta.columns``, or a selectable's ``c.keys()``).
    A filter on an unknown column, or with an operator its field doesn't
    take, raises a 422 - it is never dropped, which would widen the result.
    ``meta`` (the DocType's :class:`~grunt.document.meta.Meta`) enables
    MultiLink filters and relative days (``today-30``) on its date fields.
    ``@me`` is *user* - one running as the system for someone (a prepared or
    scheduled report) - else the context's user."""
    user = user or session_user()
    me = stamp_user(user) if user else None
    try:
        if meta is None:
            return parse_filters(filters, fields=columns, me=me)
        multilinks = {f.fieldname for f in meta.get_multilink_fields()}
        return parse_filters(
            filters,
            fields=columns,
            multilinks=multilinks,
            dates=meta.date_fields,
            users=meta.user_fields,
            me=me,
        )
    except ValueError as e:
        raise unprocessable(str(e)) from None


async def linked_tables(expr: Expr) -> dict[str, Table]:
    """The table of every DocType a ``Linked`` node in *expr* reads."""
    tables: dict[str, Table] = {}
    for name in linked_doctypes(expr):
        meta = await doctype_registry.get_meta(name)
        if meta is None:  # a predicate only names DocTypes it just loaded
            raise LookupError(f"DocType {name!r} disappeared while filtering")
        tables[name] = meta.table
    return tables


async def where_clause(expr: Expr, table: Any, doctype: str | None) -> ColumnElement[bool]:
    """*expr* as a WHERE clause on *table* (the rows of *doctype*)."""
    return to_sql(expr, table, doctype=doctype, tables=await linked_tables(expr))


async def where(stmt: Any, expr: Expr, table: Any, doctype: str | None) -> Any:
    """*stmt* with *expr* ANDed onto its WHERE (unchanged for ``TRUE``)."""
    if expr == TRUE:
        return stmt
    return stmt.where(await where_clause(expr, table, doctype))
