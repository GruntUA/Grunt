"""Workflow engine - state machine for DocType documents.

A transition is applied through the regular update pipeline (``grunt.save_doc``),
so the controller's ``validate``/``after_save`` and every hook run as for any
save; :func:`grunt.workflow.transition.current_transition` tells them which
transition is in progress.

While a DocType has an active workflow (see grunt/workflow/guard.py):

* its state field changes only through transitions (the internal system user -
  imports, fixtures, migrations - is exempt);
* a state's ``edit_roles`` limits who may edit/delete the document in it;
* an ``on_edit`` transition is applied automatically when a user allowed to
  take it edits the document in its ``from_state``.

After a transition: activity log entry, the comment (``require_comment``) on
the document, notifications (``notify``, grunt/workflow/notify.py), the
``on_transition`` hook and a websocket broadcast.
"""

import contextlib
from datetime import datetime
from html import escape
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.db.commit import on_commit
from grunt.document.api import documents
from grunt.document.serde import same_instant
from grunt.errors import ApplicationError, stale_document
from grunt.events import fire as fire_hook
from grunt.i18n import _
from grunt.local import as_system, ignoring_permissions, require_session
from grunt.log import log
from grunt.permissions.perms import ALL, user_perms
from grunt.permissions.roles import get_roles
from grunt.workflow import approvals
from grunt.workflow.actors import previous_actor, stored_owner
from grunt.workflow.registry import get_active_workflow
from grunt.workflow.transition import ActiveTransition, _active, is_self_approval, user_may_take
lazy from grunt.api.v1.ws import manager
lazy from grunt.metadata.doctype import DocType, WorkflowState, WorkflowTransition
lazy from grunt.notification.service import notification_service

# Values key carrying the dialog's comment for a `require_comment` transition.
COMMENT_KEY = "__comment"
# ``apply_transition(seen=...)``: the caller does not say which text was seen.
NOT_CHECKED: Any = object()


class WorkflowEngine:
    async def get_state(self, doctype: DocType, doc: dict) -> WorkflowState | None:
        workflow = await get_active_workflow(doctype.name)
        if not workflow:
            return None
        state_value = doc.get(workflow.state_field)
        return next(
            (s for s in workflow.states if s.state == state_value),
            None,
        )

    async def get_available_transitions(
        self,
        doctype: DocType,
        doc: dict,
        user: str,
        *,
        on_edit: bool = False,
    ) -> list[WorkflowTransition]:
        """Transitions *user* may apply now - buttons, or with ``on_edit`` the automatic ones."""
        workflow = await get_active_workflow(doctype.name)
        if not workflow:
            return []
        current_state = await self.get_state(doctype, doc)
        current_state_name = current_state.state if current_state else None

        available: list[WorkflowTransition] = []
        here = [
            t
            for t in workflow.transitions
            if t.from_state == current_state_name and t.on_edit == on_edit
        ]
        owner = await stored_owner(doctype.name, doc, here)
        roles = await get_roles(user)
        unrestricted = ALL in await user_perms(user)
        for t in workflow.transitions:
            if t.from_state != current_state_name or t.on_edit != on_edit:
                continue
            # Named approvers need no role; nobody else may take it, whatever theirs.
            if t.approvers_field:
                pass
            elif approvals.needs_approvals(t):
                if not await approvals.holds_role(doctype.name, doc, t, user):
                    continue
            elif not user_may_take(t, roles, unrestricted=unrestricted):
                continue
            if is_self_approval(t, owner, user):
                continue
            if approvals.needs_approvals(t) and not await approvals.may_approve(
                doctype.name, doc, t, user
            ):
                continue
            # Check condition - transitions with prompt_fields defer this check
            # to apply_transition(), once the dialog values are merged in, since
            # the condition often depends on a field the dialog itself fills in.
            if (
                t.condition
                and not t.prompt_fields
                and not self.eval_condition(t.condition, doc, user)
            ):
                continue
            available.append(t)
        return available

    async def apply_transition(
        self,
        doctype: DocType,
        doc_id: str,
        action: str,
        user: str,
        session: AsyncSession,
        engine: AsyncEngine,
        values: dict | None = None,
        *,
        seen: Any = NOT_CHECKED,
    ) -> dict:
        """Take the transition *action*. *seen* - the ``modified_at`` of the
        document the person decided on: an approval of any other text, or of an
        unknown one (``None``), is refused (409). Code calling this vouches for
        the text itself and leaves it out."""
        workflow = await get_active_workflow(doctype.name)
        collected = workflow is not None and any(
            t.action == action and approvals.needs_approvals(t) for t in workflow.transitions
        )
        committed = (
            await approvals.lock_document(doctype.name, doc_id, workflow.state_field)
            if workflow and collected
            else None
        )
        doc = await documents.get_doc(doctype.name, doc_id)

        available = await self.get_available_transitions(doctype, doc, user)
        transition = next((t for t in available if t.action == action), None)

        # Several people decide at once: the document may have moved just now.
        if transition and committed is not None and committed[0] != transition.from_state:
            transition = None
        # Before "unavailable": whoever moved it changed it - show that.
        asked = approvals.needs_approvals(transition) if transition else collected
        if asked and seen is not NOT_CHECKED:
            stored = committed[1] if committed else doc.get("modified_at")
            if not same_instant(seen, stored):
                raise stale_document()
        if not transition:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_("The transition is unavailable"),
            )

        if not workflow:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_("The document has no Workflow configured"),
            )

        values = dict(values or {})
        comment = str(values.pop(COMMENT_KEY, None) or "").strip() or None
        if transition.require_comment and not comment:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_("Add a comment"),
            )

        updates: dict = {}
        if transition.prompt_fields:
            # Only fields the transition explicitly asks for can be written
            # this way - an RPC caller can't sneak other fields in via `values`.
            for fieldname in transition.prompt_fields:
                if fieldname in values:
                    updates[fieldname] = values[fieldname]

            if transition.condition:
                merged_doc = {**doc, **state_updates(workflow, transition.to_state), **updates}
                if not self.eval_condition(transition.condition, merged_doc, user):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=_("Fill in the required fields"),
                    )

        if not approvals.needs_approvals(transition):
            return await self._apply(
                workflow, doctype.name, doc, transition, user, updates, comment
            )
        # A refused final save takes the last decision back with it.
        async with session.begin_nested():
            current = await approvals.decide(doctype.name, doc, transition, user, comment)
            if current.complete:
                return await self.complete(
                    workflow, doctype.name, doc, transition, user, comment, updates
                )
        await self._decided(doctype.name, doc, transition, user, comment)
        # The state is the same: the form tells how many are still waited for.
        given = {"needed": current.needed, "given": len(current.approved)}
        return {**doc, "__approvals": given}

    async def _decided(
        self,
        doctype: str,
        doc: dict,
        transition: WorkflowTransition,
        user: str,
        comment: str | None,
    ) -> None:
        """A decision that does not move the document yet: comment, rules, broadcast."""
        if comment:
            await _add_comment(doctype, doc["name"], transition.action, comment)
        await self.announce(doctype, doc, transition, user, comment=comment)
        _broadcast(doctype, doc["name"], {"action": transition.action})

    async def announce(
        self,
        doctype: str,
        doc: dict[str, Any],
        transition: WorkflowTransition,
        user: str,
        *,
        comment: str | None = None,
        cancelled: bool = False,
    ) -> None:
        """Run the ``on_approval`` Notification rules: a decision that does not
        move the document yet, or decisions cancelled by an edit."""
        current = await approvals.status(doctype, doc, transition)
        try:
            await notification_service.evaluate_rules(
                require_session(),
                "on_approval",
                doctype,
                doc,
                user,
                extra={
                    "action": transition.action,
                    "from_state": transition.from_state,
                    "to_state": transition.to_state,
                    "comment": comment or "",
                    "cancelled": cancelled,
                    "approved": len(current.approved),
                    "needed": current.needed,
                },
            )
        except Exception:
            log.exception("workflow.approval_notify_error", doctype=doctype)

    async def complete(
        self,
        workflow: Any,
        doctype: str,
        doc: dict,
        transition: WorkflowTransition,
        user: str,
        comment: str | None,
        updates: dict | None = None,
    ) -> dict:
        """Apply a transition that has all its approvals. Approvers, named or by
        role, may have no write access of their own - the workflow lets them."""
        return await self._apply(
            workflow,
            doctype,
            doc,
            transition,
            user,
            updates or {},
            comment,
            bypass=True,
        )

    async def _apply(
        self,
        workflow: Any,
        doctype: str,
        doc: dict,
        transition: WorkflowTransition,
        user: str,
        updates: dict,
        comment: str | None,
        *,
        bypass: bool = False,
    ) -> dict:
        updates = {**state_updates(workflow, transition.to_state), **updates}
        active = ActiveTransition(
            doctype=doctype,
            doc_id=doc["name"],
            from_state=doc.get(workflow.state_field),
            to_state=transition.to_state,
            action=transition.action,
            transition=transition,
            comment=comment,
            user=user,
        )
        # The full update pipeline (validate, after_save, hooks, versions) -
        # `grunt.save_doc` also enforces the doctype's own write permission,
        # so a reader can't move a document through its workflow.
        token = _active.set(active)
        try:
            with ignoring_permissions() if bypass else contextlib.nullcontext():
                updated = await documents.save_doc(doctype, doc["name"], updates)
        finally:
            _active.reset(token)

        await self.finish_transition(active, updated, user, require_session())
        if not bypass:
            return updated
        # Saved past the permissions: show only what the person may see - the
        # new state may have taken the document out of their sight.
        try:
            return await documents.get_doc(doctype, doc["name"])
        except ApplicationError, HTTPException:
            return {"name": doc["name"], workflow.state_field: transition.to_state}

    async def finish_transition(
        self,
        active: ActiveTransition,
        doc: dict,
        user: str,
        session: AsyncSession,
    ) -> None:
        """After a transition is saved: log, comment, notify, hooks, broadcast."""
        # Who performed the previous action - read before this one is logged
        # (a "Previous actor" recipient of the transition's notifications).
        previous = None
        with contextlib.suppress(Exception):
            previous = await previous_actor(active.doctype, active.doc_id)

        with contextlib.suppress(Exception):
            await self._log_activity(
                doctype=active.doctype,
                doc_id=active.doc_id,
                action="Workflow",
                user=user,
                details={
                    "from": active.from_state,
                    "to": active.to_state,
                    "action": active.action,
                    "comment": active.comment,
                },
                session=session,
            )

        if active.comment:
            try:
                await _add_comment(active.doctype, active.doc_id, active.action, active.comment)
            except Exception:
                log.exception("workflow.comment_error", doctype=active.doctype)

        # The transition's Notification rules (event on_transition) - here, in
        # the transaction, not in a worker: the previous actor is known now.
        try:
            await notification_service.evaluate_rules(
                session,
                "on_transition",
                active.doctype,
                doc,
                user,
                extra={
                    "action": active.action,
                    "from_state": active.from_state,
                    "to_state": active.to_state,
                    "comment": active.comment or "",
                    "previous": previous or "",
                },
            )
        except Exception:
            log.exception("workflow.notify_error", doctype=active.doctype)

        try:
            await fire_hook(
                "on_transition",
                doctype=active.doctype,
                doc=doc,
                from_state=active.from_state,
                to_state=active.to_state,
                action=active.action,
                comment=active.comment,
                user=user,
                session=session,
            )
        except Exception:
            log.exception("hook.on_transition_error")

        data = {"action": active.action, "to_state": active.to_state}
        _broadcast(active.doctype, active.doc_id, data)

    async def _log_activity(
        self,
        doctype: str,
        doc_id: str,
        action: str,
        user: str,
        details: dict,
        session: AsyncSession,
    ) -> None:
        with as_system(session):
            await documents.new_doc(
                "ActivityLog",
                {
                    "ref_doctype": doctype,
                    "doc_id": doc_id,
                    "action": action,
                    "user": user,
                    "details": details,
                },
            )

    def eval_condition(self, condition: str, doc: dict, user: str) -> bool:
        try:
            from simpleeval import simple_eval

            result = simple_eval(
                condition, functions={"now": datetime.now}, names={"doc": doc, "user": user}
            )
            return bool(result)
        except Exception as e:
            # Fail closed: a broken condition must not open the transition to
            # everyone - the button disappears and the log says why.
            log.warning(
                "workflow.condition_eval_failed",
                condition=condition,
                user=user,
                error=f"{type(e).__name__}: {e}",
            )
            return False


def state_updates(workflow: Any, to_state: str) -> dict[str, Any]:
    """Fields written on entering *to_state*: the state itself and its ``update_field``."""
    updates: dict[str, Any] = {workflow.state_field: to_state}
    state = next((s for s in workflow.states if s.state == to_state), None)
    if state and state.update_field:
        updates[state.update_field] = state.update_value
    return updates


def _broadcast(doctype: str, doc_id: str, data: dict[str, Any]) -> None:
    """After the commit - an open form reloads the document in its new state."""

    async def send() -> None:
        with contextlib.suppress(Exception):
            await manager.broadcast_doc(doctype, doc_id, "workflow_transition", data)

    on_commit(send)


async def _add_comment(doctype: str, doc_id: str, action: str, comment: str) -> None:
    """The transition's comment on the document's comment thread."""
    text = escape(comment).replace("\n", "<br>")
    await documents.new_doc(
        "Comment",
        {
            "reference_doctype": doctype,
            "reference_id": doc_id,
            "content": f"<p><strong>{escape(action)}</strong></p><p>{text}</p>",
            "comment_type": "Comment",
        },
    )


workflow_engine = WorkflowEngine()
