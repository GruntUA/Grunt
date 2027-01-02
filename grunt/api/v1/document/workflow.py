"""Workflow RPC methods (``/api/v1/method/...``).

RPC: grunt.api.v1.document.workflow.get_workflow_transitions
RPC: grunt.api.v1.document.workflow.apply_workflow_transition
"""

from typing import Any

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.errors import not_found
from grunt.i18n import _
from grunt.local import require_engine, require_session
from grunt.metadata.registry import doctype_registry
from grunt.workflow.engine import workflow_engine
from grunt.workflow.registry import get_active_workflow
lazy from grunt.document.api import documents
lazy from grunt.workflow import approvals


@whitelist(method="GET")
async def get_workflow_transitions(doctype: str, doc_id: str) -> list[dict[str, Any]]:
    """Return available workflow transitions for a document."""
    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})

    if not await get_active_workflow(doctype):
        return []

    doc = await documents.get_doc(doctype, doc_id)
    user = acting_user()
    transitions = await workflow_engine.get_available_transitions(dt.doc, doc, user.name)
    out: list[dict[str, Any]] = [
        {
            "action": t.action,
            "to_state": t.to_state,
            "prompt_fields": t.prompt_fields,
            "require_comment": t.require_comment,
            "confirm": t.confirm,
        }
        for t in transitions
    ]
    for item, t in zip(out, transitions, strict=True):
        if approvals.needs_approvals(t):
            current = await approvals.status(doctype, doc, t)
            item["approvals"] = {"needed": current.needed, "given": len(current.approved)}
    return out


@whitelist(method="POST")
async def apply_workflow_transition(
    doctype: str,
    doc_id: str,
    action: str,
    values: dict[str, Any] | None = None,
    modified_at: str | None = None,
) -> dict[str, Any]:
    """Apply a workflow transition to a document.

    ``values`` fills in the transition's ``prompt_fields`` (e.g. a note
    entered in a dialog) - fields not declared on the transition are ignored;
    ``values["__comment"]`` is the comment of a ``require_comment`` transition.
    ``modified_at`` is that of the document on the screen: a transition that
    collects approvals is refused (409) without it or when it is outdated.
    """
    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})

    user = acting_user()
    session = require_session()

    return await workflow_engine.apply_transition(
        dt.doc, doc_id, action, user.name, session, require_engine(), values, seen=modified_at
    )
