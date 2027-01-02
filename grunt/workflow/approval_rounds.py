"""What a save does to the approvals of a document (:mod:`grunt.workflow.approvals`).

Called by the write pipeline (:mod:`grunt.core_pipeline`): the people named are
checked right before the document is stored, as the hooks left them; then they
get access, an edit cancels the decisions of the round, leaving the state closes it.
"""

from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException
from fastapi import status as http

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.auth.user_display import user_names
from grunt.db.api import db
from grunt.i18n import _
from grunt.local import as_system, stamp_user
from grunt.metadata.registry import doctype_registry
from grunt.permissions.rbac import permission_checker
from grunt.workflow import approvals
from grunt.workflow.engine import workflow_engine
from grunt.workflow.transition import current_transition
lazy from grunt.document.api import documents
lazy from grunt.metadata.doctype import WorkflowTransition
lazy from grunt.workflow.registry import ResolvedWorkflow


async def check_people(
    doctype: str, doc: dict[str, Any], transitions: list[WorkflowTransition], owner: str | None
) -> None:
    """Refuse (400) a document nobody could approve: entering a state that
    collects approvals, or changing the list while it is there."""
    for t in transitions:
        if not t.approvers_field:
            continue
        people = await approvals.approvers(doctype, doc, t)
        if not people:
            _refuse(_("“%(action)s”: nobody is named to approve the document"), t)
        with as_system():
            active = await db.get_all(
                "User", filters={"name__in": people, "is_active": True}, pluck="name", limit=None
            )
        idle = [u for u in people if u not in active]
        if idle:
            names = await user_names(idle)
            _refuse(
                _("“%(action)s”: no active account: %(people)s"),
                t,
                people=", ".join(names.get(u) or u for u in idle),
            )
        if t.deny_self_approval and owner in people:
            names = await user_names([owner])
            _refuse(
                _("“%(action)s”: the author can't approve the document: %(people)s"),
                t,
                people=names.get(owner) or owner,
            )
        if t.approvals_needed > len(people):
            _refuse(
                _("“%(action)s” needs %(needed)s approvals, people named: %(count)s"),
                t,
                needed=t.approvals_needed,
                count=len(people),
            )


def _refuse(message: str, transition: WorkflowTransition, **values: Any) -> None:
    raise HTTPException(
        status_code=http.HTTP_400_BAD_REQUEST,
        detail=message % {"action": transition.action, **values},
    )


async def grant_access(doctype: str, doc: dict[str, Any], people: Iterable[str]) -> None:
    """Let *people* read the document - a share, for those who can't."""
    meta = await doctype_registry.get_meta(doctype)
    for user in sorted(set(people)):
        if await permission_checker.check(meta, "read", doc, user=user):
            continue
        with as_system():
            await documents.new_doc(
                "SharedWith",
                {
                    "reference_doctype": doctype,
                    "reference_id": doc["name"],
                    "user": user,
                    "permission": "Read",
                },
            )


async def _named(
    doctype: str, doc: dict[str, Any], transitions: list[WorkflowTransition]
) -> set[str]:
    return {u for t in transitions for u in await approvals.approvers(doctype, doc, t)}


async def before_store(
    workflow: ResolvedWorkflow,
    doctype: str,
    existing: dict[str, Any] | None,
    row: dict[str, Any],
    user: str,
) -> None:
    """Check the approvers of a document entering a collecting state (created in
    it, too), or whose list changes in one. The system's own saves - imports,
    migrations - are let through unless they are a transition."""
    if stamp_user(user) == SYSTEM_USER_ID and current_transition() is None:
        return
    state = row.get(workflow.state_field)
    waiting = [t for t in approvals.collected(workflow, state) if t.approvers_field]
    if not waiting:
        return
    if existing is None:
        # Not stored yet: a list left out of it is an empty one.
        row = {**{str(t.approvers_field).split(".")[0]: None for t in waiting}, **row}
    elif state == existing.get(workflow.state_field):
        waiting = [
            t
            for t in waiting
            if await approvals.approvers(doctype, row, t)
            != await approvals.approvers(doctype, existing, t)
        ]
    if waiting:
        await check_people(doctype, row, waiting, (existing or row).get("owner"))


async def after_insert(workflow: ResolvedWorkflow, doctype: str, row: dict[str, Any]) -> None:
    """A document created in a collecting state is readable to its approvers."""
    waiting = approvals.collected(workflow, row.get(workflow.state_field))
    await grant_access(doctype, row, await _named(doctype, row, waiting))


async def after_update(
    workflow: ResolvedWorkflow,
    doctype: str,
    before: dict[str, Any],
    after: dict[str, Any],
    user: str,
) -> dict[str, Any] | None:
    """Settle the decisions after a save. Returns the document when a shorter
    list of approvers completed a transition."""
    old, state = before.get(workflow.state_field), after.get(workflow.state_field)
    doc_id = str(after["name"])
    waiting = approvals.collected(workflow, state)
    people = await _named(doctype, after, waiting)
    if old != state:
        await approvals.end_round(doctype, doc_id, old, "closed_at")
        # Who was asked keeps the document in sight, though a rule showed it
        # to them only in the state it has left.
        people |= await _named(doctype, before, approvals.collected(workflow, old))
        await grant_access(doctype, after, people)
        return None
    if not waiting:
        return None
    await grant_access(doctype, after, people)
    actor = stamp_user(user)
    if actor == SYSTEM_USER_ID:
        return None
    meta = await doctype_registry.get_meta(doctype)
    assert meta is not None  # just saved
    columns: dict[str, set[str]] = {}
    for t in waiting:
        if t.approvers_field:
            first, *rest = str(t.approvers_field).split(".")
            columns.setdefault(first, set()).update(rest[:1])
    changed = await approvals.changed_content(meta, before, after, columns)
    if changed - {workflow.state_field}:
        cancelled = await approvals.end_round(doctype, doc_id, state, "cancelled_at")
        for t in waiting:
            if t.action in cancelled:
                await workflow_engine.announce(doctype, after, t, actor, cancelled=True)
        return None
    for t in waiting:
        if await approvals.approvers(doctype, before, t) == await approvals.approvers(
            doctype, after, t
        ):
            continue
        if not (await approvals.status(doctype, after, t, lock=True)).complete:
            continue
        if t.condition and not workflow_engine.eval_condition(t.condition, after, actor):
            continue
        return await workflow_engine.complete(workflow, doctype, after, t, actor, None)
    return None
