"""Automations started by time, not by a write.

- **Schedule** - by a cron expression, in the site's time zone, without a
  document. Every minute :func:`run_scheduled` queues the automations whose
  ``next_run`` has come and moves it on; a change to the rule takes effect at
  once (``next_run`` is recomputed on save) - no scheduler restart.
- **Days before / after date** - daily at 08:00 :func:`run_date_automations`
  finds the documents whose date field falls on the matching day (the same
  search the notification date rules use) and queues a run for each whose
  condition holds - at most one a day per document.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from apscheduler.triggers.cron import CronTrigger

from grunt.automation.dispatch import queue_run
from grunt.automation.expressions import condition_holds
from grunt.claims import claim
from grunt.db.api import GruntDB
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.tasks.broker import retryable_task
from grunt.utils.dates import local_day_start, local_today, site_timezone
lazy from grunt.notification.date_rules import due_documents
lazy from grunt.site.manager import site_manager

_db = GruntDB()  # stateless: reads through the context's session

DATE_TRIGGERS = {"Days before date": "days_before", "Days after date": "days_after"}


def next_run(cron: str, after: datetime | None = None) -> datetime:
    """The first moment of *cron* (site time) after *after* (default: now), in UTC.
    ``ValueError`` for an expression that is not cron."""
    trigger = CronTrigger.from_crontab(cron.strip(), timezone=site_timezone())
    # APScheduler gives the first moment at or after its "now" - strictly after *after*.
    moment = trigger.get_next_fire_time(None, (after or datetime.now(UTC)) + timedelta(seconds=1))
    if moment is None:
        raise ValueError(cron)
    return moment.astimezone(UTC)


def _as_utc(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


async def queue_due(now: datetime) -> int:
    """Queue every scheduled automation due at *now*; returns how many."""
    rules = await _db.get_all(
        "Automation",
        filters={"trigger": "Schedule", "is_enabled": True},
        fields=["name", "trigger", "cron", "next_run", "condition"],
        limit=None,
    )
    queued = 0
    for rule in rules:
        due = _as_utc(rule.next_run)
        try:
            following = next_run(str(rule.cron or ""), now)
        except ValueError:
            log.warning("automation.bad_cron", automation=rule.name, cron=rule.cron)
            continue
        if due is not None and due <= now:
            passed, error = condition_holds(dict(rule), None)
            if passed:
                await queue_run(rule.name, doctype=None, doc=None, trigger="Schedule", error=error)
                queued += 1
        if due is None or due <= now:
            await _db.set_value("Automation", rule.name, "next_run", following)
    return queued


@retryable_task()
async def run_scheduled(now: str | None = None) -> int:
    """Every minute: queue the scheduled automations that are due."""
    moment = datetime.fromisoformat(now) if now else datetime.now(UTC)
    site = site_manager.get_active_site()
    async with (
        site_manager.get_session_maker(site)() as session,
        system_context(session, site_manager.get_engine(site)),
    ):
        queued = await queue_due(moment)
        await session.commit()
    return queued


async def queue_dated(rule: dict[str, Any], today: date) -> int:
    """Queue a run of *rule* for each document due today not yet run today."""
    since = local_day_start(today)
    shaped = {**rule, "event": DATE_TRIGGERS[rule["trigger"]]}
    queued = 0
    for doc in await due_documents(shaped, today):
        already = await _db.exists(
            "AutomationRun",
            {"automation": rule["name"], "doc_name": str(doc.name), "created_at__gte": since},
        )
        if already:
            continue
        passed, error = condition_holds(rule, dict(doc))
        if not passed:
            continue
        # The AutomationRun above is written only when the run is delivered:
        # an overlapping run of this job would pass that check too (#382).
        if not await claim(f"automation:{rule['name']}:{doc.name}:{today}"):
            continue
        await queue_run(
            rule["name"],
            doctype=str(rule["ref_doctype"]),
            doc=dict(doc),
            trigger=str(rule["trigger"]),
            error=error,
            session=require_session(),
        )
        queued += 1
    return queued


@retryable_task()
async def run_date_automations(today: str | None = None) -> int:
    """Daily (08:00): queue the automations counted from a date field."""
    day = date.fromisoformat(today) if today else local_today()
    site = site_manager.get_active_site()
    total = 0
    async with (
        site_manager.get_session_maker(site)() as session,
        system_context(session, site_manager.get_engine(site)),
    ):
        rules = await _db.get_all(
            "Automation",
            filters={"trigger__in": list(DATE_TRIGGERS), "is_enabled": True},
            limit=None,
        )
        for rule in rules:
            try:
                total += await queue_dated(dict(rule), day)
                await session.commit()
            except Exception:
                await session.rollback()
                log.exception("automation.date_rule_failed", automation=rule["name"])
    return total
