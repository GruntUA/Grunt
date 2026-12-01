"""Trial run - an automation tried on a chosen document, nothing kept.

The administrator sees what each step would do before turning the rule on.
The steps run for real - the same runner, as the same user, through the same
permissions - in the request's transaction, and then it is rolled back: the
documents written, the outbox messages (webhooks, other automations set off,
pushes) and the notifications' rows go with it, and what waited for the commit
(:func:`grunt.db.commit.on_commit`) is dropped. The whole transaction, not a
savepoint: a savepoint's rollback keeps the ``on_commit`` queue.

What the report gives for each step: its status and message, the document's
fields it changed (before → after), what it would send - the outbox messages
it put (:func:`grunt.outbox.capture`) and the notification deliveries it wrote.
A "Wait" step doesn't wait: it says until when the run would, and checks the
condition again as the real run would then. A step not ``trial_safe`` (a
document action - an app's code, which may call a remote server) is not run.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import grunt.outbox as outbox
from grunt.automation.expressions import condition_holds
from grunt.automation.runner import (
    SUCCESS,
    Observer,
    _acting_user,
    _get,
    _local,
    _params,
    _run_as,
    _run_steps,
    _status,
)
from grunt.automation.steps import StepContext, get_step, recheck_after_wait, wait_delta
from grunt.db.api import GruntDB
from grunt.document.base import SYS_FIELDS
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import require_session, session_user, system_context
lazy from grunt.document.api import documents
lazy from grunt.notification.channels import get_channel

_db = GruntDB()  # stateless: reads through the context's session

SCHEDULE = "Schedule"
# Set by every save - not what a step changed.
_NOT_CHANGES = SYS_FIELDS | {"modified_at", "modified_by", "_version"}
_WEBHOOK = "grunt.webhook.service.deliver_webhook"
_AUTOMATION = "grunt.automation.runner.run_automation"
MAX_BODY = 2000


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def changes(old: dict[str, Any] | None, new: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The fields that differ between two states of a document."""
    if old is None or new is None:
        return []
    out = []
    for key in sorted(set(old) | set(new)):
        if key in _NOT_CHANGES or key.startswith("_"):
            continue
        before, after = _jsonable(old.get(key)), _jsonable(new.get(key))
        if before != after and not (before in (None, "") and after in (None, "")):
            out.append({"field": key, "before": before, "after": after})
    return out


def describe(message: dict[str, Any]) -> dict[str, Any] | None:
    """An outbox message in words; ``None`` - the notification deliveries tell it."""
    handler, payload = message["handler"], message.get("payload") or {}
    if handler == _AUTOMATION:
        return {
            "kind": "automation",
            "text": _("Would set off the automation “%(name)s”") % {"name": payload["automation"]},
        }
    if handler == _WEBHOOK:
        if payload.get("event") == "notification":
            return None  # a notification's webhook channel - its delivery says it
        return {
            "kind": "webhook",
            "text": _("Webhook “%(name)s”: %(method)s %(url)s")
            % {
                "name": payload.get("webhook"),
                "method": payload.get("method") or "POST",
                "url": payload.get("url") or "",
            },
            "body": str(payload.get("body") or "")[:MAX_BODY],
        }
    if "delivery" in payload:
        return None  # a notification's channel - its delivery says it
    return {"kind": "other", "text": handler}


@dataclass(slots=True)
class _Watch(Observer):
    """Notes what each step of the trial changed and would send."""

    doctype: str | None
    name: str | None
    since: datetime
    sent: list[dict[str, Any]] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    wait_total: timedelta = timedelta()  # the waits so far - the next one starts after them

    async def current(self) -> dict[str, Any] | None:
        """The document as the trial has it now (``None`` - gone, or none)."""
        if not self.doctype or not self.name:
            return None
        async with system_context():
            return await _get(self.doctype, self.name)

    async def _deliveries(self) -> list[dict[str, Any]]:
        async with system_context():
            rows = await _db.get_all(
                "NotificationDelivery",
                filters={"created_at__gte": self.since},
                fields=["name", "subject", "recipient", "channel", "status", "reason"],
                order_by="created_at",
                order="asc",
                limit=None,
            )
        found = []
        for row in rows:
            if row.name in self.seen:
                continue
            self.seen.add(str(row.name))
            channel = get_channel(str(row.channel or ""))
            found.append(
                {
                    "kind": "notification",
                    "text": _("Notification “%(subject)s” → %(recipient)s (%(channel)s)")
                    % {
                        "subject": row.subject or "-",
                        "recipient": row.recipient or "-",
                        "channel": _(channel.label) if channel else row.channel,
                    },
                    "status": row.status,
                    "reason": row.reason,
                }
            )
        return found

    async def before_step(self, ctx: StepContext) -> Any:
        return await self.current(), len(self.sent)

    async def after_step(self, ctx: StepContext, row: dict[str, Any], mark: Any, ok: bool) -> None:
        old, count = mark
        new_messages = self.sent[count:]
        if not ok:
            del self.sent[count:]  # the step's savepoint took them back
            return
        effects = [d for d in map(describe, new_messages) if d is not None]
        effects += await self._deliveries()
        row["changes"] = changes(old, await self.current())
        row["effects"] = effects

    async def waited(
        self, rule: dict[str, Any], ctx: StepContext, row: dict[str, Any], step: dict[str, Any]
    ) -> str | None:
        params = _params(step)
        self.wait_total += wait_delta(params)
        until = datetime.now(UTC) + self.wait_total
        when = _local(until)
        row.update(status=SUCCESS, message=_("Would wait until %(when)s") % {"when": when})
        if not recheck_after_wait(params):
            return None
        doc = await self.current() if self.doctype else None
        if self.doctype and doc is None:
            return _("Not run: after the wait the document would no longer exist")
        passed, error = condition_holds(rule, doc, ctx.before, ctx.user)
        if error:
            return error
        if not passed:
            row["message"] += " - " + _("then the condition would no longer hold")
            return _("Not run: after the wait the automation's condition would no longer hold")
        return None


async def run(automation: str, doc_name: str | None = None) -> dict[str, Any]:
    """Try *automation* on the document *doc_name* (none for a schedule) and
    report each step. Rolls back the current transaction - whatever else the
    request wrote with it is gone too: call it in a request of its own."""
    session = require_session()
    try:
        rule = dict(await documents.get_doc("Automation", automation))
        doctype = None if rule.get("trigger") == SCHEDULE else rule.get("ref_doctype") or None
        if doctype and not doc_name:
            throw(_("Choose a document to try the automation on"), "VALIDATION_ERROR")
        doc = dict(await documents.get_doc(doctype, doc_name)) if doctype else None
        actor = session_user() or ""
        message: dict[str, Any] = {
            "automation": rule["name"],
            "doctype": doctype,
            "doc_name": doc_name if doctype else None,
            "user": actor,
            "trigger": rule.get("trigger"),
            "chain": [rule["name"]],
        }
        passed, condition_error = condition_holds(rule, doc, doc, actor)
        email = await _run_as(rule, message, doc)
        report: dict[str, Any] = {
            "automation": rule["name"],
            "title": rule.get("title"),
            "doctype": doctype,
            "doc_name": message["doc_name"],
            "run_as": email,
            "condition": {"holds": bool(passed) and not condition_error, "error": condition_error},
            "steps": [],
            "status": None,
            "error": None,
        }
        user, error = await _acting_user(email)
        if error:
            report.update(status="Failed", error=error)
            return _jsonable(report)

        ctx = StepContext(
            automation=rule,
            doctype=doctype,
            doc=doc,
            before=doc,
            user=email,
            trigger=str(rule.get("trigger") or ""),
        )
        watch = _Watch(doctype, message["doc_name"], since=datetime.now(UTC))
        with outbox.capture() as sent:
            watch.sent = sent
            results, _pause = await _run_steps(
                rule, message, ctx, user, list(rule.get("steps") or []), observer=watch
            )
        for row in results:
            spec = get_step(str(row.get("step_type") or ""))
            row["title"] = row.get("label") or (_(spec.label) if spec else row.get("step_type"))
        report.update(steps=results, status=_status(results))
        return _jsonable(report)
    finally:
        await session.rollback()
