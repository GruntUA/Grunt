"""DocType playground - try a DocType out in Studio, nothing kept.

The administrator fills in the DocType's form and sees the document the server
would make of it (defaults, naming, computed fields, validation errors) and what
a list request returns - with that document among the rows. Both run for real,
as the current user, through the same permissions and hooks as the REST API,
in the request's transaction, which is then rolled back: the document, the
naming counters, the outbox messages (webhooks, automations) and the
notifications' rows go with it, and what waited for the commit is dropped. The
messages it would have sent are reported, like an automation's trial run
(:mod:`grunt.automation.trial`).

Not undone: what an app's own code does outside the database (a remote call in
a controller hook).
"""

import re
from typing import Any

from fastapi import HTTPException

from grunt.errors import ApplicationError, throw
from grunt.i18n import _
from grunt.local import require_session
lazy import grunt.outbox as outbox
lazy from grunt.api.v1.docs.utils import default_sort
lazy from grunt.automation.trial import _jsonable, delivery, describe
lazy from grunt.document.api import documents
lazy from grunt.document.base import SYS_FIELDS
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.notification import delivery_log
lazy from grunt.query.parse import split_key

MAX_LIMIT = 100
_FIELD_ERROR = re.compile(r"^([a-zA-Z0-9_]+):\s*(.+)$", re.DOTALL)


def _refusal(exc: Exception, fieldnames: set[str]) -> dict[str, Any]:
    """A refused request as the client would see it, with the messages about
    the DocType's own fields keyed by field (``"code: too short"``)."""
    if isinstance(exc, ApplicationError):
        status, code, message, details = exc.status_code, exc.code, exc.message, []
    else:
        assert isinstance(exc, HTTPException)
        status, code = exc.status_code, getattr(exc, "code", None)
        detail = exc.detail
        details = list(
            getattr(exc, "details", None) or (detail if isinstance(detail, list) else [])
        )
        message = detail if isinstance(detail, str) else "; ".join(map(str, details))
    fields: dict[str, str] = {}
    for item in details or [message]:
        match = _FIELD_ERROR.match(str(item))
        if match and match[1] in fieldnames:
            fields.setdefault(match[1], match[2])
    return _jsonable(
        {"status": status, "code": code, "message": message, "details": details, "fields": fields}
    )


async def run(
    doctype: str,
    doc: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create *doc* (as ``POST /api/v1/docs/{doctype}``) and run the list
    *query* (``filters``, ``fields``, ``order_by``, ``order``, ``limit``, as
    ``GET /api/v1/docs/{doctype}``) after it; report both and roll back.
    Rolls back the current transaction - call it in a request of its own."""
    dt = await doctype_registry.get_or_none(doctype)
    if dt is None:
        throw(_("DocType “%(doctype)s” not found") % {"doctype": doctype}, "NOT_FOUND")
    if dt.is_child or dt.is_singleton or not dt.has_table:
        throw(_("The playground is for DocTypes with documents of their own"), "VALIDATION_ERROR")
    fieldnames = {f.fieldname for f in dt.fields}

    report: dict[str, Any] = {"doctype": doctype, "created": None, "list": None, "effects": []}
    session = require_session()
    # Its own savepoint, rolled back below: in SQLite's implicit mode the outer
    # rollback alone would not undo the first savepoint's release (see trial).
    point = await session.begin_nested()
    try:
        with outbox.capture() as sent, delivery_log.trial() as delivered:
            if doc is not None:
                report["created"] = await _create(doctype, doc, fieldnames)
            if query is not None:
                report["list"] = await _list(doctype, query, fieldnames)
        effects = [d for d in map(describe, sent) if d is not None]
        report["effects"] = effects + [delivery(d) for d in delivered]
        return _jsonable(report)
    finally:
        if point.is_active:
            await point.rollback()
        await session.rollback()


async def _create(doctype: str, doc: dict[str, Any], fieldnames: set[str]) -> dict[str, Any]:
    # A refused insert is taken back alone: the list still runs after it.
    point = await require_session().begin_nested()
    try:
        created = await documents.new_doc(doctype, dict(doc))
    except (ApplicationError, HTTPException) as exc:
        await point.rollback()
        return {"error": _refusal(exc, fieldnames)}
    return {"doc": _jsonable(dict(created))}


async def _list(doctype: str, query: dict[str, Any], fieldnames: set[str]) -> dict[str, Any]:
    limit = max(1, min(int(query.get("limit") or 20), MAX_LIMIT))
    order_by, order = await default_sort(doctype, query.get("order_by"), query.get("order"))
    filters = query.get("filters") or None
    point = await require_session().begin_nested()
    try:
        result = await documents.get_list(
            doctype,
            filters=filters,
            fields=query.get("fields") or None,
            limit=limit,
            order_by=order_by,
            order=order,
        )
    except (ApplicationError, HTTPException) as exc:
        await point.rollback()
        return {"error": _refusal(exc, fieldnames)}
    return {"result": _jsonable(result.to_dict()), "ignored": _ignored(filters, fieldnames)}


def _ignored(filters: Any, fieldnames: set[str]) -> list[str]:
    """The filter keys on no field of the DocType - the list skips them
    without a word, which is what the playground is there to show."""
    if not isinstance(filters, dict):
        return []
    known = fieldnames | SYS_FIELDS
    return [
        key for key in filters if (field := split_key(key)[0]) not in known and "." not in field
    ]
