"""Running an automation - the outbox handler behind every queued run.

One run is one transaction: the outbox commits it together with taking the
message off the queue (:mod:`grunt.outbox`), so a crash runs it again from the
start instead of half-way. Each step runs in a savepoint of its own: a failed
step is rolled back alone, logged, and - unless ``stop_on_error`` - the next
one still runs. The steps act as the run's user (``run_as``), so they can do
only what that user may. The run and each step's result are written to
``AutomationRun``.

A "Wait" step pauses the run: it is logged as ``Waiting`` and an outbox
message due when the wait is over (:func:`resume_automation`) carries what the
rest needs - the steps as they were when the run started (an edit of the rule
meanwhile doesn't shift them), the results so far (their outputs are
``steps[n]`` of the later ones; the log entry may be gone by then - it is
kept 30 days), the step to go on from. Going on, the run reads the document
again: gone - the run stops; the automation's condition no longer holds (unless
the wait says not to check it) - it stops too.
"""

import json
import time
import traceback
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

import grunt.outbox as outbox
from grunt.auth.constants import SYSTEM_USER_ID
from grunt.automation import chain as automation_chain
from grunt.automation.expressions import ExpressionError, condition_holds, evaluate, render
from grunt.automation.steps import (
    WAIT,
    StepContext,
    StepError,
    StepType,
    get_step,
    recheck_after_wait,
    wait_delta,
)
from grunt.claims import claim
from grunt.db.api import GruntDB
from grunt.errors import ApplicationError
from grunt.i18n import _
from grunt.local import require_engine, require_session, system_context
from grunt.log import log
from grunt.utils.dates import site_timezone
lazy from grunt.auth.current import user_context
lazy from grunt.auth.users import get_user_by_id
lazy from grunt.document.api import documents

_db = GruntDB()  # stateless: reads through the context's session

SUCCESS, FAILED, SKIPPED = "Success", "Failed", "Skipped"
WAITING, CANCELLED, RUNNING = "Waiting", "Cancelled", "Running"
MAX_MESSAGE = 2000
#: What a step row of ``AutomationRun`` keeps.
_ROW_FIELDS = ("step_type", "label", "status", "duration_ms", "message", "output", "traceback")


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
    """The id of the user the steps act as."""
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


def _local(moment: datetime) -> str:
    return moment.astimezone(site_timezone()).strftime("%Y-%m-%d %H:%M")


class Observer:
    """Watches a run step by step - a trial run (:mod:`grunt.automation.trial`)
    notes what each step changed and would send; a "Wait" step doesn't pause."""

    async def before_step(self, ctx: StepContext) -> Any:
        """Called before a step's handler; what it returns comes back to :meth:`after_step`."""

    async def after_step(self, ctx: StepContext, row: dict[str, Any], mark: Any, ok: bool) -> None:
        """Called after a step's handler - *ok* ``False``: it failed (rolled back)."""

    async def waited(
        self, rule: dict[str, Any], ctx: StepContext, row: dict[str, Any], step: dict[str, Any]
    ) -> str | None:
        """A "Wait" step instead of a pause: fill *row*; a message - the run would stop there."""
        return None


@dataclass(slots=True)
class Pause:
    """Where a run stopped to wait: the "Wait" step's 0-based index, and until when."""

    index: int
    until: datetime


async def _execute(
    rule: dict[str, Any],
    ctx: StepContext,
    steps: list[dict[str, Any]],
    *,
    start: int = 0,
    results: list[dict[str, Any]] | None = None,
    observer: Observer | None = None,
) -> tuple[list[dict[str, Any]], Pause | None]:
    """Run *steps* in order from *start*; one result row per step (added to
    *results* - the rows of the steps before *start*). Stops at a "Wait" step:
    the :class:`Pause` says where; the steps after it have no rows yet. With an
    *observer* (a trial) a wait doesn't pause, and a step that is not
    ``trial_safe`` is not run."""
    session = require_session()
    results = results if results is not None else []
    stopped: str | None = None  # why the rest is not run
    for index in range(start, len(steps)):
        step, position = steps[index], index + 1
        row: dict[str, Any] = {"step_type": step.get("step_type"), "label": step.get("label")}
        results.append(row)
        if stopped:
            row.update(status=SKIPPED, message=stopped)
            continue
        started = time.monotonic()
        mark: Any = None
        observed = False  # the observer saw the step start
        try:
            spec = get_step(str(step.get("step_type") or ""))
            if spec is None:
                raise StepError(_("Unknown step “%(step)s”") % {"step": step.get("step_type")})
            if spec.needs_doc and not ctx.doc:
                raise StepError(_("This step needs a document"))
            if not evaluate(step.get("condition"), ctx.template_context()):
                row.update(status=SKIPPED, message=_("Condition not met"))
                continue
            if spec.key == WAIT:
                until = datetime.now(UTC) + wait_delta(_params(step))
                if observer is not None:
                    stopped = await observer.waited(rule, ctx, row, step)
                    continue
                row.update(status=WAITING, message=_("Until %(when)s") % {"when": _local(until)})
                return results, Pause(index, until)
            if observer is not None and not spec.trial_safe:
                row.update(
                    status=SKIPPED,
                    message=_("Not run in a trial: the step may act outside the database"),
                )
                continue
            params = await _rendered(spec, _params(step), ctx)
            if observer is not None:
                mark = await observer.before_step(ctx)
                observed = True
            async with session.begin_nested():
                outcome = await spec.handler(ctx, params) or {}
            ctx.steps[position] = outcome.get("output")
            row.update(status=SUCCESS, message=str(outcome.get("message") or "")[:MAX_MESSAGE])
            if outcome.get("output") is not None:
                row["output"] = outcome["output"]
            if observer is not None:
                await observer.after_step(ctx, row, mark, True)
        except Exception as exc:  # noqa: BLE001 - a failed step is logged, not raised
            row.update(status=FAILED, message=error_message(exc)[:MAX_MESSAGE])
            if not isinstance(exc, StepError | ExpressionError | HTTPException | ApplicationError):
                row["traceback"] = traceback.format_exc()[-8000:]
                log.exception("automation.step_failed", automation=rule["name"], step=position)
            if rule.get("stop_on_error"):
                stopped = _("Not run: an earlier step failed")
            if observer is not None and observed:
                await observer.after_step(ctx, row, mark, False)
        finally:
            row["duration_ms"] = int((time.monotonic() - started) * 1000)
    return results, None


def _run_values(
    rule: dict[str, Any],
    message: dict[str, Any],
    *,
    status: str,
    user: str,
    duration_ms: int,
    steps: list[dict[str, Any]] | None,
    error: str | None,
    pause: Pause | None,
) -> dict[str, Any]:
    return {
        "automation": rule["name"],
        "status": status,
        "trigger": message.get("trigger"),
        "ref_doctype": message.get("doctype") or None,
        "doc_name": message.get("doc_name") or None,
        "run_as": user,
        "depth": len(message.get("chain") or []),
        "duration_ms": duration_ms,
        "steps": [{k: r.get(k) for k in _ROW_FIELDS} for r in steps or []],
        "error": error,
        "resume_at": pause.until if pause else None,
    }


async def _record(
    rule: dict[str, Any],
    message: dict[str, Any],
    *,
    status: str,
    user: str,
    started: float,
    steps: list[dict[str, Any]] | None = None,
    error: str | None = None,
    pause: Pause | None = None,
    run: str | None = None,
    spent_ms: int = 0,
) -> str:
    """Write the run's log entry (update *run* when it is still there); its name."""
    values = _run_values(
        rule,
        message,
        status=status,
        user=user,
        duration_ms=spent_ms + int((time.monotonic() - started) * 1000),
        steps=steps,
        error=error,
        pause=pause,
    )
    async with system_context():
        if run and await _get("AutomationRun", run) is not None:
            await documents.save_doc("AutomationRun", run, values)
            return run
        created = await documents.new_doc("AutomationRun", values)
    return str(created["name"])


async def _acting_user(run_as: str) -> tuple[Any, str | None]:
    """The user the steps act as (``None`` - the system itself), or why they can't."""
    # Set off by the system itself (a job, a migration) - the steps act as it too.
    if run_as == SYSTEM_USER_ID:
        return None, None
    user = await get_user_by_id(run_as) if run_as else None
    if user is None or not user.is_active:
        error = _("The user to run as (%(user)s) is missing or inactive") % {"user": run_as or "-"}
        return None, error
    return user, None


async def _run_steps(
    rule: dict[str, Any],
    message: dict[str, Any],
    ctx: StepContext,
    user: Any,
    steps: list[dict[str, Any]],
    *,
    start: int = 0,
    results: list[dict[str, Any]] | None = None,
    observer: Observer | None = None,
) -> tuple[list[dict[str, Any]], Pause | None]:
    """:func:`_execute` as the run's user, inside the run's chain."""
    session = require_session()
    token = automation_chain.chain.set(tuple(message.get("chain") or [rule["name"]]))
    try:
        acting = (
            user_context(session, require_engine(), user)
            if user is not None
            else system_context(session)
        )
        async with acting:
            return await _execute(rule, ctx, steps, start=start, results=results, observer=observer)
    finally:
        automation_chain.chain.reset(token)


def _step_snapshot(step: dict[str, Any]) -> dict[str, Any]:
    return {k: step.get(k) for k in ("step_type", "label", "condition", "params")}


async def _park(
    message: dict[str, Any],
    *,
    run: str,
    steps: list[dict[str, Any]],
    results: list[dict[str, Any]],
    pause: Pause,
    user: str,
    spent_ms: int,
) -> None:
    """Queue the rest of the run for when the wait is over."""
    keep = ("automation", "doctype", "doc_name", "before", "user", "trigger", "chain")
    payload = {k: message.get(k) for k in keep}
    if message.get("trigger") == "Deleted":
        payload["doc"] = message.get("doc")  # what the steps see - the document is gone
    payload.update(
        run=run,
        resume_from=pause.index + 1,
        steps=[_step_snapshot(s) for s in steps],
        results=[{k: r.get(k) for k in _ROW_FIELDS} for r in results],
        run_as=user,
        spent_ms=spent_ms,
    )
    await outbox.put(resume_automation, payload, due_at=pause.until)


async def _finish(
    rule: dict[str, Any],
    message: dict[str, Any],
    ctx: StepContext,
    user: Any,
    run_as: str,
    steps: list[dict[str, Any]],
    *,
    started: float,
    start: int = 0,
    results: list[dict[str, Any]] | None = None,
    run: str | None = None,
    spent_ms: int = 0,
) -> None:
    """Run the steps from *start* and log the run - finished, or waiting again."""
    results, pause = await _run_steps(rule, message, ctx, user, steps, start=start, results=results)
    status = WAITING if pause else _status(results)
    name = await _record(
        rule,
        message,
        status=status,
        user=run_as,
        started=started,
        steps=results,
        pause=pause,
        run=run,
        spent_ms=spent_ms,
    )
    if pause is not None:
        spent = spent_ms + int((time.monotonic() - started) * 1000)
        await _park(
            message,
            run=name,
            steps=steps,
            results=results,
            pause=pause,
            user=run_as,
            spent_ms=spent,
        )


async def run_automation(message: dict[str, Any]) -> None:
    """Outbox handler: run the automation *message* names, then log the run."""
    started = time.monotonic()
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

    run_as = await _run_as(rule, message, doc)
    user, error = await _acting_user(run_as)
    if error:
        await _record(rule, message, status=FAILED, user=run_as, started=started, error=error)
        return

    ctx = StepContext(
        automation=rule,
        doctype=message.get("doctype"),
        doc=doc,
        before=message.get("before"),
        user=run_as,
        trigger=str(message.get("trigger") or ""),
    )
    await _finish(rule, message, ctx, user, run_as, list(rule.get("steps") or []), started=started)


async def _get(doctype: str, name: str) -> dict[str, Any] | None:
    try:
        return dict(await documents.get_doc(doctype, name))
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


async def resume_automation(message: dict[str, Any]) -> None:
    """Outbox handler: go on with a run after its "Wait" step."""
    started = time.monotonic()
    run, start = str(message["run"]), int(message["resume_from"])
    # Delivered twice (a run that outlasted its outbox claim) - once is enough.
    if not await claim(f"automation:resume:{run}:{start}"):
        return
    async with system_context():
        logged = await _get("AutomationRun", run)
        # Waiting -> Running in one UPDATE: of this and a cancel (the same
        # UPDATE from Waiting) only one finds the run still waiting - the other
        # waits for its commit (the row's lock) and changes nothing.
        if logged is not None and not await _db.bulk_update(
            "AutomationRun", {"name": run, "status": WAITING}, {"status": RUNNING}
        ):
            return  # cancelled meanwhile

    steps = list(message.get("steps") or [])
    results = [dict(r) for r in message.get("results") or []]
    run_as = str(message.get("run_as") or "")
    spent = int(message.get("spent_ms") or 0)
    rule = await _get("Automation", str(message["automation"]))

    async def stop(status: str, error: str) -> None:
        if results and results[-1].get("status") == WAITING:
            results[-1].update(status=FAILED if status == FAILED else SKIPPED, message=error)
        await _record(
            rule or {"name": message["automation"]},
            message,
            status=status,
            user=run_as,
            started=started,
            steps=results,
            error=error,
            run=run,
            spent_ms=spent,
        )

    if rule is None:
        await stop(CANCELLED, _("Not run on: the automation was deleted"))
        return
    if not rule.get("is_enabled"):
        await stop(CANCELLED, _("Not run on: the automation was turned off"))
        return

    doc = await _load_doc(message)
    if message.get("doc_name") and doc is None:
        await stop(SKIPPED, _("Not run on: the document no longer exists"))
        return
    if 0 < start <= len(steps) and recheck_after_wait(_params(steps[start - 1])):
        passed, error = condition_holds(rule, doc, message.get("before"), message.get("user") or "")
        if error:
            await stop(FAILED, error)
            return
        if not passed:
            await stop(SKIPPED, _("Not run on: the automation's condition no longer holds"))
            return

    user, error = await _acting_user(run_as)
    if error:
        await stop(FAILED, error)
        return

    if results and results[-1].get("status") == WAITING:
        results[-1].update(status=SUCCESS, message=_("Waited"))
    ctx = StepContext(
        automation=rule,
        doctype=message.get("doctype"),
        doc=doc,
        before=message.get("before"),
        user=run_as,
        trigger=str(message.get("trigger") or ""),
    )
    ctx.steps = {i: r["output"] for i, r in enumerate(results, 1) if r.get("output") is not None}
    await _finish(
        rule,
        message,
        ctx,
        user,
        run_as,
        steps,
        started=started,
        start=start,
        results=results,
        run=run,
        spent_ms=spent,
    )


async def cancel_run(name: str, by: str) -> bool:
    """Cancel the waiting run *name*; ``False`` - it is not waiting. Its outbox
    message goes too: a wait may outlast the log entry (kept 30 days), and
    without the entry the message would not know the run was cancelled."""
    async with system_context():
        logged = await _get("AutomationRun", name)
        # Only from Waiting - a run going on right now has made it Running
        # (resume_automation): it is not cancelled half-way.
        if logged is None or not await _db.bulk_update(
            "AutomationRun", {"name": name, "status": WAITING}, {"status": CANCELLED}
        ):
            return False
        rows = [{k: r.get(k) for k in _ROW_FIELDS} for r in logged.get("steps") or []]
        if rows and rows[-1].get("status") == WAITING:
            rows[-1].update(status=SKIPPED, message=_("Cancelled by %(user)s") % {"user": by})
        await documents.save_doc(
            "AutomationRun",
            name,
            {
                "status": CANCELLED,
                "steps": rows,
                "error": _("Cancelled by %(user)s") % {"user": by},
                "resume_at": None,
            },
        )
        await outbox.drop(resume_automation, lambda payload: payload.get("run") == name)
    return True
