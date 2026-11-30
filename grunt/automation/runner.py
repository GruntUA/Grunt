"""Running an automation - the outbox handler behind every queued run.

One run is one transaction: the outbox commits it together with taking the
message off the queue (:mod:`grunt.outbox`), so a crash runs it again from the
start instead of half-way. Each step runs in a savepoint of its own: a failed
step is rolled back alone, logged, and - unless ``stop_on_error`` - the next
one still runs. The steps act as the run's user (``run_as``), so they can do
only what that user may. The run and each step's result are written to
``AutomationRun``.
"""

import json
import time
import traceback
from typing import Any

from fastapi import HTTPException

from grunt.auth.constants import SYSTEM_USER_EMAIL
from grunt.automation import chain as automation_chain
from grunt.automation.expressions import ExpressionError, evaluate, render
from grunt.automation.steps import StepContext, StepError, StepType, get_step
from grunt.errors import ApplicationError
from grunt.i18n import _
from grunt.local import require_engine, require_session, system_context
from grunt.log import log
lazy from grunt.auth.current import user_context
lazy from grunt.auth.users import get_user_by_email
lazy from grunt.document.api import documents

SUCCESS, FAILED, SKIPPED = "Success", "Failed", "Skipped"
MAX_MESSAGE = 2000


def error_message(exc: BaseException) -> str:
    """What went wrong, in words a person reads - not a class name."""
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, list):
            return "; ".join(str(d.get("message", d) if isinstance(d, dict) else d) for d in detail)
        if isinstance(detail, dict):
            return str(detail.get("message") or detail)
        return str(detail)
    if isinstance(exc, ApplicationError):
        return str(getattr(exc, "message", None) or exc)
    return str(exc) or exc.__class__.__name__


def _params(step: dict[str, Any]) -> dict[str, Any]:
    raw = step.get("params") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise StepError(_("The step's parameters are not JSON")) from exc
    return dict(raw) if isinstance(raw, dict) else {}


async def _rendered(spec: StepType, params: dict[str, Any], ctx: StepContext) -> dict[str, Any]:
    """*params* with the templatable ones rendered."""
    context = ctx.template_context()
    out = dict(params)
    for p in spec.params:
        name = p["fieldname"]
        if p.get("templatable") and name in out:
            out[name] = await render(out[name], context)
    return out


async def _run_as(rule: dict[str, Any], message: dict[str, Any], doc: dict[str, Any] | None) -> str:
    """The email the steps act as."""
    mode = rule.get("run_as") or "Triggering user"
    if mode == "User":
        return str(rule.get("run_as_user") or "")
    if mode == "Document owner":
        return str((doc or {}).get("owner") or "")
    return str(message.get("user") or rule.get("owner") or "")


async def _load_doc(message: dict[str, Any]) -> dict[str, Any] | None:
    """The run's document as it is now; after a delete - as it was."""
    doctype, name = message.get("doctype"), message.get("doc_name")
    if not doctype or not name:
        return None
    if message.get("trigger") == "Deleted":
        return dict(message.get("doc") or {})
    try:
        return dict(await documents.get_doc(doctype, name))
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


def _status(results: list[dict[str, Any]]) -> str:
    failed = sum(r["status"] == FAILED for r in results)
    if not failed:
        return SUCCESS
    return "Partially failed" if any(r["status"] == SUCCESS for r in results) else FAILED


async def _execute(
    rule: dict[str, Any], ctx: StepContext, steps: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Run *steps* in order; one result row per step."""
    session = require_session()
    results: list[dict[str, Any]] = []
    stopped = False
    for position, step in enumerate(steps, start=1):
        row: dict[str, Any] = {"step_type": step.get("step_type"), "label": step.get("label")}
        results.append(row)
        if stopped:
            row.update(status=SKIPPED, message=_("Not run: an earlier step failed"))
            continue
        started = time.monotonic()
        try:
            spec = get_step(str(step.get("step_type") or ""))
            if spec is None:
                raise StepError(_("Unknown step “%(step)s”") % {"step": step.get("step_type")})
            if spec.needs_doc and not ctx.doc:
                raise StepError(_("This step needs a document"))
            if not evaluate(step.get("condition"), ctx.template_context()):
                row.update(status=SKIPPED, message=_("Condition not met"))
                continue
            params = await _rendered(spec, _params(step), ctx)
            async with session.begin_nested():
                outcome = await spec.handler(ctx, params) or {}
            ctx.steps[position] = outcome.get("output")
            row.update(status=SUCCESS, message=str(outcome.get("message") or "")[:MAX_MESSAGE])
            if outcome.get("output") is not None:
                row["output"] = outcome["output"]
        except Exception as exc:  # noqa: BLE001 - a failed step is logged, not raised
            row.update(status=FAILED, message=error_message(exc)[:MAX_MESSAGE])
            if not isinstance(exc, StepError | ExpressionError | HTTPException | ApplicationError):
                row["traceback"] = traceback.format_exc()[-8000:]
                log.exception("automation.step_failed", automation=rule["name"], step=position)
            stopped = bool(rule.get("stop_on_error"))
        finally:
            row["duration_ms"] = int((time.monotonic() - started) * 1000)
    return results


async def _record(
    rule: dict[str, Any],
    message: dict[str, Any],
    *,
    status: str,
    user: str,
    started: float,
    steps: list[dict[str, Any]] | None = None,
    error: str | None = None,
) -> None:
    async with system_context():
        await documents.new_doc(
            "AutomationRun",
            {
                "automation": rule["name"],
                "status": status,
                "trigger": message.get("trigger"),
                "ref_doctype": message.get("doctype") or None,
                "doc_name": message.get("doc_name") or None,
                "run_as": user,
                "depth": len(message.get("chain") or []),
                "duration_ms": int((time.monotonic() - started) * 1000),
                "steps": steps or [],
                "error": error,
            },
        )


async def run_automation(message: dict[str, Any]) -> None:
    """Outbox handler: run the automation *message* names, then log the run."""
    started = time.monotonic()
    session = require_session()
    try:
        rule = dict(await documents.get_doc("Automation", message["automation"]))
    except HTTPException as exc:
        if exc.status_code == 404:
            return  # deleted since
        raise
    if not rule.get("is_enabled"):
        return

    if message.get("error") == "depth":
        chain = " → ".join(message.get("chain") or [])
        error = _("Not run: automations set each other off too deep (%(chain)s)") % {"chain": chain}
        await _record(rule, message, status=SKIPPED, user="", started=started, error=error)
        return
    if message.get("error"):
        await _record(
            rule, message, status=FAILED, user="", started=started, error=message["error"]
        )
        return

    doc = await _load_doc(message)
    if message.get("doc_name") and doc is None:
        error = _("The document no longer exists")
        await _record(rule, message, status=SKIPPED, user="", started=started, error=error)
        return

    email = await _run_as(rule, message, doc)
    # Set off by the system itself (a job, a migration) - the steps act as it too.
    user: Any = None
    if email != SYSTEM_USER_EMAIL:
        user = await get_user_by_email(email) if email else None
        if user is None or not user.is_active:
            error = _("The user to run as (%(user)s) is missing or inactive") % {
                "user": email or "-"
            }
            await _record(rule, message, status=FAILED, user=email, started=started, error=error)
            return

    ctx = StepContext(
        automation=rule,
        doctype=message.get("doctype"),
        doc=doc,
        before=message.get("before"),
        user=email,
        trigger=str(message.get("trigger") or ""),
    )
    token = automation_chain.chain.set(tuple(message.get("chain") or [rule["name"]]))
    try:
        acting = (
            user_context(session, require_engine(), user)
            if user is not None
            else system_context(session)
        )
        async with acting:
            results = await _execute(rule, ctx, list(rule.get("steps") or []))
    finally:
        automation_chain.chain.reset(token)
    await _record(
        rule, message, status=_status(results), user=email, started=started, steps=results
    )
