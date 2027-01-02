"""The official number of a document - ``DocType.number_field``.

Unlike the name, which every draft has, the number is given on registration:
when ``status_field`` becomes ``number_on_state``, or on creation without one.
It is counted in the document's own transaction, so a failed save takes no
number; once given it never changes and its document can't be deleted - the
journal has no gaps.
"""

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import require_session_user
from grunt.log import log
from grunt.naming.patterns import (
    MissingFieldValueError,
    build_prefix,
    field_tokens,
    format_name,
    has_counter,
    parse_pattern,
)
from grunt.naming.service import MAX_SKIPS, local_date, naming_service
from grunt.utils.dates import local_today


def number_key(doctype: str, fieldname: str, period: str, day: date, prefix: str) -> str:
    """The counter's key in ``NamingSeries``; *prefix* - the number's text
    before the counter, which has a count of its own."""
    return f"{doctype}.{fieldname}:{_span(period, day)}:{prefix}"


def current_number_key(dt: Any) -> str:
    """The counter's key for a document registered today; a field before the
    counter stays as ``{field}`` - its value is not known here."""
    parts = parse_pattern(dt.number_pattern or "")
    today = local_today()
    prefix = build_prefix(parts, now=today, values={f: f"{{{f}}}" for f in field_tokens(parts)})
    return number_key(dt.name, dt.number_field, dt.number_period, today, prefix)


def _span(period: str, day: date) -> str:
    return {"Yearly": f"{day:%Y}", "Monthly": f"{day:%Y-%m}"}.get(period, "")


async def assign_number(doc: Any, dt: Any, existing: dict[str, Any] | None) -> None:
    """Give *doc*, about to be stored over *existing* (``None`` - a new one),
    its number when it is being registered; keep the number it has."""
    fieldname = dt.number_field
    if not fieldname:
        return
    row = doc.data
    _keep_number(dt, row, existing)
    if row.get(fieldname) or not _registering(dt, row, existing):
        return

    day = _number_date(dt, row)
    parts = parse_pattern(await doc.get_number_pattern(day))
    if not has_counter(parts):
        throw(
            _("The number pattern of “%(doctype)s” has no counter") % {"doctype": _(dt.label)},
            "VALIDATION_ERROR",
        )
    try:
        # Before counting: an empty field must not hold the counter.
        format_name(parts, counter=0, now=day, values=row)
        prefix = build_prefix(parts, now=day, values=row)
    except MissingFieldValueError as exc:
        throw(
            _("Fill in “%(field)s”: the document's number is built from it")
            % {"field": _(dt.get_label(exc.fieldname))},
            "VALIDATION_ERROR",
        )
    key = number_key(dt.name, fieldname, dt.number_period, day, prefix)
    for _attempt in range(MAX_SKIPS):
        counter = await naming_service.next_counter(key, doc.session)
        number = format_name(parts, counter=counter, now=day, values=row)
        # An import brought it, or the counter was set back.
        if not await _taken(dt, number, day, doc.session):
            break
        log.info("number.skipped_taken", key=key, number=number)
    else:
        throw(
            _("The next %(count)s names of series “%(prefix)s” are all taken: set its counter")
            % {"count": MAX_SKIPS, "prefix": key},
            "VALIDATION_ERROR",
        )
    row[fieldname] = number
    log.info("number.given", doctype=dt.name, id=row.get("name"), number=row[fieldname])


async def _taken(dt: Any, number: str, day: date, session: AsyncSession) -> bool:
    """Whether a document of the same period already has *number*. Without a
    date field there is nothing to tell the periods apart by."""
    if not dt.has_table or (dt.number_period != "Never" and not dt.number_date_field):
        return False
    table = dt.table
    stmt = select(table.c.name).where(table.c[dt.number_field] == number)
    if dt.number_period != "Never":
        first = day.replace(day=1) if dt.number_period == "Monthly" else date(day.year, 1, 1)
        month = first.month + 1 if dt.number_period == "Monthly" else 13
        after = date(first.year + 1, 1, 1) if month > 12 else first.replace(month=month)
        when = table.c[dt.number_date_field]
        stmt = stmt.where(when >= first, when < after)
    return (await session.execute(stmt.limit(1))).first() is not None


def _keep_number(dt: Any, row: dict[str, Any], existing: dict[str, Any] | None) -> None:
    """Only the core gives numbers: one sent with a new document (a copy) is
    dropped, a change of a stored one refused. Imports bring their own."""
    if require_session_user() == SYSTEM_USER_ID:
        return
    fieldname = dt.number_field
    if existing is None:
        row[fieldname] = None
    elif (row.get(fieldname) or None) != (existing.get(fieldname) or None):
        throw(
            _("“%(field)s” is given on registration and can't be changed")
            % {"field": _(dt.get_label(fieldname))},
            "VALIDATION_ERROR",
        )
    elif row.get(fieldname):
        _keep_period(dt, row, existing)


def _keep_period(dt: Any, row: dict[str, Any], existing: dict[str, Any]) -> None:
    """The date of a registered document may be corrected, but not moved to
    another count, where the same number may be someone else's."""
    fieldname = dt.number_date_field
    before = existing.get(fieldname) if fieldname else None
    if before in (None, ""):
        return
    after = row.get(fieldname)
    if after in (None, "") or _span(dt.number_period, local_date(after)) != _span(
        dt.number_period, local_date(before)
    ):
        throw(
            _("“%(field)s” of a registered document can't be cleared or moved to another period")
            % {"field": _(dt.get_label(fieldname))},
            "VALIDATION_ERROR",
        )


def _registering(dt: Any, row: dict[str, Any], existing: dict[str, Any] | None) -> bool:
    state = dt.number_on_state
    if not state:
        return existing is None
    if row.get(dt.status_field) != state:
        return False
    return existing is None or existing.get(dt.status_field) != state


def _number_date(dt: Any, row: dict[str, Any]) -> date:
    """The date the number is counted by - today, written down, when empty."""
    fieldname = dt.number_date_field
    if not fieldname:
        return local_today()
    if row.get(fieldname) in (None, ""):
        row[fieldname] = local_today()
    return local_date(row[fieldname])


async def refuse_numbered_delete(
    dt: Any, existing: dict[str, Any], user: str, session: AsyncSession
) -> None:
    """A registered document stays in the journal: it is cancelled, not deleted.

    The row is locked until the deletion ends, and its number read anew: the
    document may have been registered since *existing* was loaded."""
    if not dt.number_field or user == SYSTEM_USER_ID:
        return
    number = existing.get(dt.number_field)
    if dt.has_table:
        table = dt.table
        stmt = select(table.c[dt.number_field]).where(table.c.name == existing["name"])
        number = (await session.execute(stmt.with_for_update())).scalar_one_or_none()
    if not number:
        return
    throw(
        _("“%(name)s” is registered under No. %(number)s and can't be deleted: cancel it instead")
        % {"name": existing.get("name"), "number": number},
        "VALIDATION_ERROR",
    )
