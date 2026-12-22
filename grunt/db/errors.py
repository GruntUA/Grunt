"""Translate low-level database errors into user-friendly HTTP responses."""

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError

from grunt.db.dialects import dialect_for
from grunt.document.meta import Meta
from grunt.i18n import _
from grunt.metadata.compiler import CHILD_COLUMNS, unique_together_columns


def _field_label(dt: Any, col_name: str) -> str:
    if dt is None:
        return col_name

    return Meta(dt).get_label(col_name)


def _unique_columns(violation: Any, dt: Any) -> tuple[str, ...]:
    """The fields a unique violation is about - reported, or read off our index
    name: a ``unique_together`` entry's, or ``uq_<table>_<field>``."""
    if violation.columns:
        return violation.columns
    constraint = violation.constraint
    if not constraint:
        return ()
    if dt is not None and dt.unique_together:
        table_name = Meta(dt).table.name
        if columns := unique_together_columns(dt, table_name, constraint):
            return columns
    prefix = f"uq_{violation.table}_" if violation.table else None
    if prefix and constraint.startswith(prefix):
        return (constraint.removeprefix(prefix),)
    return ()


def friendly_integrity_error(exc: IntegrityError, dt: Any, bind: Any) -> HTTPException:
    """Convert a DB ``IntegrityError`` into a user-friendly 422/409 HTTPException.

    *bind* - the session (or engine) the statement ran on: its dialect tells
    what was violated (``Dialect.integrity_violation``), and the message names
    the offending field's label rather than the raw driver text.
    """
    violation = dialect_for(bind).integrity_violation(exc)
    kind = violation.kind if violation else None

    if kind == "not_null":
        if violation and violation.column:
            label = _field_label(dt, violation.column)
            message = _("Field “%(label)s” is required and cannot be empty.") % {"label": _(label)}
        else:
            message = _("A required field is empty.")
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=message)

    if kind == "foreign_key":
        message = _(
            "The record refers to a record that does not exist, or other records still refer to it."
        )
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)

    if kind == "check":
        message = _("A value does not meet the database's rules.")
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=message)

    # unique - or a violation the dialect could not tell apart
    columns = _unique_columns(violation, dt) if violation and kind == "unique" else ()
    if dt is not None and dt.is_child:
        # Unique within one document: its parent_* columns are not for the user
        columns = tuple(c for c in columns if c not in CHILD_COLUMNS) or columns
    if len(columns) == 1 and dt is not None:
        label = _field_label(dt, columns[0])
        message = _("The value of field “%(label)s” already exists. Enter a unique value.") % {
            "label": _(label)
        }
    elif columns and dt is not None:
        labels = ", ".join(_("“%(label)s”") % {"label": _(_field_label(dt, c))} for c in columns)
        message = _(
            "A record with the same values of fields %(labels)s already exists. "
            "Change at least one of them."
        ) % {"labels": labels}
    else:
        message = _("A record with this value already exists. Enter a unique value.")

    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)
