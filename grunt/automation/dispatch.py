"""From a document event to a queued automation run.

A stage of the event bus (:mod:`grunt.events`, wired in :mod:`grunt.core_events`):
for each enabled automation of the document's type whose trigger and condition
match, an outbox message (:mod:`grunt.outbox`) is written in the same
transaction - the run happens after the commit, in its own transaction
(:func:`grunt.automation.runner.run_automation`); a rollback runs nothing.

Loops: an automation never sets itself off (its own steps' writes are not
matched against it), and a chain of automations setting each other off stops
at :data:`MAX_DEPTH` - the run that would go deeper is logged as Skipped.
"""

from typing import Any

import grunt.outbox as outbox
from grunt.automation.chain import current_chain
from grunt.automation.expressions import ExpressionError, evaluate
from grunt.automation.index import automations_for
from grunt.log import log
from grunt.utils.changes import field_changed
lazy from grunt.automation.runner import run_automation

MAX_DEPTH = 5

# Their own writes would only feed the log back into itself.
_SKIP = frozenset({"Automation", "AutomationRun"})


def _user(kwargs: dict[str, Any]) -> str:
    user = kwargs.get("user")
    return str(getattr(user, "email", user) or "")


def trigger_matches(
    rule: dict[str, Any],
    doc: dict[str, Any],
    before: dict[str, Any] | None,
    transition: dict[str, Any],
) -> bool:
    """What the trigger asks beyond the event: the field that changed and
    how, or the workflow action."""
    trigger = rule.get("trigger")
    if trigger == "Field changed":
        return field_changed(
            before,
            doc,
            str(rule.get("watch_field") or ""),
            rule.get("from_value"),
            rule.get("to_value"),
        )
    if trigger == "Workflow transition":
        wanted = {a.strip() for a in str(rule.get("workflow_actions") or "").splitlines()}
        wanted.discard("")
        return not wanted or transition.get("action") in wanted
    return True


async def on_document_event(**kwargs: Any) -> None:
    """Event-bus stage: queue a run of every matching automation."""
    doctype, event, session = kwargs.get("doctype"), kwargs["event"], kwargs.get("session")
    doc = kwargs.get("doc")
    if not doctype or not doc or session is None or doctype in _SKIP:
        return
    rules = await automations_for(str(doctype), event)
    if not rules:
        return

    chain = current_chain()
    before = kwargs.get("before")
    transition = {k: kwargs.get(k) for k in ("action", "from_state", "to_state", "comment")}
    user = _user(kwargs)
    for rule in rules:
        if rule["name"] in chain:
            continue  # its own steps' writes
        if not trigger_matches(rule, doc, before, transition):
            continue
        passed, error = condition_holds(rule, doc, before, user)
        if not passed:
            continue
        await queue_run(
            rule["name"],
            doctype=str(doctype),
            doc=doc,
            before=before,
            user=user,
            trigger=str(rule["trigger"]),
            transition=transition if event == "on_transition" else None,
            error=error,
            session=session,
        )


def condition_holds(
    rule: dict[str, Any],
    doc: dict[str, Any] | None,
    before: dict[str, Any] | None = None,
    user: str = "",
) -> tuple[bool, str | None]:
    """Whether the rule's condition lets a run be queued, and why it broke.

    A broken condition queues the run anyway, with the error - it is logged as
    Failed, with why, instead of silently never running."""
    try:
        passed = evaluate(
            rule.get("condition"),
            {"doc": doc or {}, "before": before or {}, "user": user, "trigger": rule["trigger"]},
        )
    except ExpressionError as exc:
        return True, str(exc)
    return bool(passed), None


async def queue_run(
    automation: str,
    *,
    doctype: str | None,
    doc: dict[str, Any] | None,
    before: dict[str, Any] | None = None,
    user: str = "",
    trigger: str = "",
    transition: dict[str, Any] | None = None,
    error: str | None = None,
    session: Any = None,
) -> None:
    """Write the outbox message that runs *automation* after the commit."""
    chain = current_chain()
    payload: dict[str, Any] = {
        "automation": automation,
        "doctype": doctype,
        "doc_name": str(doc.get("name") or "") if doc else None,
        # What the run sees if the document is gone by then (a delete).
        "doc": doc,
        "before": before,
        "user": user,
        "trigger": trigger,
        "transition": transition,
        "chain": [*chain, automation],
        "error": error,
    }
    if len(chain) >= MAX_DEPTH:
        payload["error"] = "depth"
        log.warning("automation.depth_limit", automation=automation, chain=list(chain))
    await outbox.put(run_automation, payload, session=session)
