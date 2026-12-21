"""Scheduled report delivery - email a ``Report`` as XLSX on a schedule.

A report opts in with ``schedule_frequency`` (Daily / Weekly / Monthly) and
``schedule_recipients``; ``schedule_time`` (site time zone), ``schedule_weekday``
and ``schedule_day_of_month`` say when. A per-minute framework job (see
``grunt.tasks.scheduler._register_framework_jobs``) sends every report whose
latest send time has passed since it was last sent, so a run the server missed
goes out on its next start; the ``report.send_now`` form action sends one
immediately.

The report runs as its owner, so row-level permissions apply exactly as they
would for that user in the UI (falls back to the system user when the owner is
not a real, active account - e.g. fixture-created reports).
"""

import calendar
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.auth.users import get_user_by_id
from grunt.claims import claim
from grunt.db.api import db
from grunt.email.service import PRIORITY_LOW, email_service
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.reports.engine import report_engine
from grunt.site.manager import site_manager
from grunt.site.settings import site_now
from grunt.tasks.broker import retryable_task

XLSX_MIMETYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def parse_recipients(raw: str | None) -> list[str]:
    """Split a comma / semicolon / newline separated address list."""
    return [r for r in (p.strip() for p in re.split(r"[,;\n]", raw or "")) if r]


DEFAULT_SEND_TIME = time(7, 0)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _as_time(value: Any) -> time:
    if isinstance(value, time):
        return value
    try:
        return time.fromisoformat(str(value)) if value else DEFAULT_SEND_TIME
    except ValueError:
        return DEFAULT_SEND_TIME


def _as_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    # Stored timestamps are UTC; a naive one comes from a driver that drops the zone.
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _month_day(year: int, month: int, day: int) -> date:
    """*day* of the month, or its last day when the month is shorter (31 -> Feb 28)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def last_slot(
    frequency: str | None,
    at: time,
    weekday: str | None,
    day_of_month: int | None,
    now: datetime,
) -> datetime | None:
    """The latest scheduled send moment at or before *now*, as a UTC instant.

    Daily - every day at *at*; Weekly - on *weekday* (Monday by default);
    Monthly - on *day_of_month* (the 1st by default; the last day of a shorter
    month). ``None`` when the report isn't scheduled.

    *at* is wall-clock time in *now*'s zone; slots are compared as instants, so
    a time skipped or repeated by a daylight-saving change is still one moment.
    """
    tz, today, now = now.tzinfo, now.date(), now.astimezone(UTC)

    def moment(d: date) -> datetime:
        return datetime.combine(d, at, tzinfo=tz).astimezone(UTC)

    if frequency == "Daily":
        d = today if moment(today) <= now else today - timedelta(days=1)
    elif frequency == "Weekly":
        wd = WEEKDAYS.index(weekday) if weekday in WEEKDAYS else 0
        d = today - timedelta(days=(today.weekday() - wd) % 7)
        if moment(d) > now:
            d -= timedelta(days=7)
    elif frequency == "Monthly":
        day = min(max(int(day_of_month or 1), 1), 31)
        d = _month_day(today.year, today.month, day)
        if moment(d) > now:
            prev = today.replace(day=1) - timedelta(days=1)
            d = _month_day(prev.year, prev.month, day)
    else:
        return None
    return moment(d)


#: The wait before the next attempt after a failed send doubles from this ...
RETRY_FIRST = timedelta(minutes=5)
#: ... up to this.
RETRY_MAX = timedelta(hours=6)


def retry_after(failures: int) -> timedelta:
    """The wait after *failures* failed sends in a row."""
    if failures < 1:
        return timedelta(0)
    return min(RETRY_FIRST * 2 ** min(failures - 1, 16), RETRY_MAX)


def due_slot(report: Mapping[str, Any], now: datetime) -> datetime | None:
    """The slot the report is due to go out for, else ``None``.

    Due when its latest send time has passed since it was last sent - or,
    never sent, since it was created (a new report waits for its first slot) -
    and, after failed sends, the wait of :func:`retry_after` is over.
    """
    slot = last_slot(
        report.get("schedule_frequency"),
        _as_time(report.get("schedule_time")),
        report.get("schedule_weekday"),
        report.get("schedule_day_of_month"),
        now,
    )
    if slot is None:
        return None
    since = _as_datetime(report.get("last_sent_at")) or _as_datetime(report.get("created_at"))
    if since is not None and since >= slot:
        return None
    failed_at = _as_datetime(report.get("schedule_failed_at"))
    wait = retry_after(int(report.get("schedule_failures") or 0))
    if failed_at is not None and now < failed_at + wait:
        return None
    return slot


def is_due(report: Mapping[str, Any], now: datetime) -> bool:
    """See :func:`due_slot`."""
    return due_slot(report, now) is not None


async def _run_as(report: dict[str, Any]) -> str:
    owner = await get_user_by_id(report.get("owner") or "")
    # Without an active owner the report runs as the system.
    return owner.name if owner is not None and owner.is_active else SYSTEM_USER_ID


async def send_report(report: dict[str, Any], session: AsyncSession) -> int:
    """Run *report*, queue it as XLSX to its recipients, stamp ``last_sent_at``.

    Returns the number of queued emails. Must run inside a system context.
    """
    recipients = parse_recipients(report.get("schedule_recipients"))
    if not recipients:
        return 0

    name = report["report_name"]
    filters = report.get("schedule_filters") or {}
    result = await report_engine.run(name, filters, await _run_as(report), session, background=True)
    xlsx = await report_engine.export_excel(result, name)

    today = datetime.now(UTC).date().isoformat()
    rows = (result.get("meta") or {}).get("rows", len(result.get("data") or []))
    subject = _("Report “%(name)s”, %(date)s") % {"name": name, "date": today}
    body = _("Report “%(name)s” as of %(date)s: %(rows)s rows. The file is attached.") % {
        "name": name,
        "date": today,
        "rows": rows,
    }
    attachment = {"filename": f"{name[:50]}.xlsx", "mimetype": XLSX_MIMETYPE, "content": xlsx}

    for to in recipients:
        await email_service.queue_email(
            session, to, subject, body, attachments=[attachment], priority=PRIORITY_LOW
        )
    sent: dict[str, Any] = {"last_sent_at": datetime.now(UTC)}
    if report.get("schedule_failures"):
        sent |= {"schedule_failures": 0, "schedule_failed_at": None}
    await db.set_value("Report", report["name"], sent)
    log.info("reports.delivered", report=name, recipients=len(recipients), rows=rows)
    return len(recipients)


_REPORT_FIELDS = [
    "name",
    "owner",
    "report_name",
    "schedule_frequency",
    "schedule_time",
    "schedule_weekday",
    "schedule_day_of_month",
    "schedule_recipients",
    "schedule_filters",
    "last_sent_at",
    "schedule_failures",
    "schedule_failed_at",
    "created_at",
    "disabled",
]


@retryable_task()
async def send_scheduled_reports() -> None:
    """Send every report whose send time has come (runs every minute)."""
    site = site_manager.get_active_site()
    maker = site_manager.get_session_maker(site)
    eng = site_manager.get_engine(site)

    async with maker() as session, system_context(session, eng):
        now = await site_now()
        reports = await db.get_all(
            "Report",
            filters={"schedule_frequency__in": ["Daily", "Weekly", "Monthly"]},
            fields=_REPORT_FIELDS,
            limit=None,
        )
        for report in reports:
            slot = None if report.disabled else due_slot(report, now)
            if slot is None:
                continue
            try:
                # Runs a minute apart may overlap: the claim lets one of them
                # send the slot, the other waits for it and skips.
                if await claim(f"report:{report.name}:{slot.isoformat()}"):
                    await send_report(report, session)
                await session.commit()
            except Exception:
                await session.rollback()
                log.exception("reports.delivery_failed", report=report.get("report_name"))
                await _record_failure(report, session)


async def _record_failure(report: Mapping[str, Any], session: AsyncSession) -> None:
    """Count a failed scheduled send, so the next attempt waits (:func:`retry_after`)."""
    try:
        failures = int(report.get("schedule_failures") or 0) + 1
        await db.set_value(
            "Report",
            report["name"],
            {"schedule_failures": failures, "schedule_failed_at": datetime.now(UTC)},
        )
        await session.commit()
    except Exception:
        await session.rollback()
        log.exception("reports.failure_not_recorded", report=report.get("report_name"))


async def send_report_now(name: str) -> int:
    """Send one report immediately, regardless of its schedule (form action)."""
    rows = await db.get_all("Report", filters={"name": name}, fields=_REPORT_FIELDS, limit=1)
    if not rows:
        throw(_("Report “%(name)s” not found") % {"name": name}, "NOT_FOUND")

    return await send_report(rows[0], require_session())
