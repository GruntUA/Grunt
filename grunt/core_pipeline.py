"""The framework's own parts in the document write pipeline (:mod:`grunt.document.pipeline`).

Workflow guards and transitions, web-page routes, outgoing webhooks, the
activity feed, realtime progress, the server scripts that may still refuse a
write and the links of contacts / addresses - subsystems above the document layer.
The pipeline imports this module by path before the first write; the document
layer itself imports none of them.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from grunt.activity import record_activity
from grunt.activity.follow import notify_followers_of_update
from grunt.api.v1.ws import manager
from grunt.contacts.links import drop_links
from grunt.document.pipeline import UpdateScope, WriteExtension, register
from grunt.errors import throw
from grunt.local import notifications_muted, rebound, require_session_user, session_user
from grunt.log import log
from grunt.scripting.server_script import server_script_runner
from grunt.webhook.service import webhook_service
from grunt.website.generator import fill_route
from grunt.workflow import approval_rounds, approvals
from grunt.workflow.engine import workflow_engine
from grunt.workflow.guard import (
    check_create,
    check_delete,
    check_update,
    final_state_errors,
    is_exempt,
)
from grunt.workflow.registry import ResolvedWorkflow, get_active_workflow
from grunt.workflow.transition import ActiveTransition, _active


class _WorkflowScope(UpdateScope):
    """Around an update of a document with a workflow: an edit that is itself an
    ``on_edit`` transition is active while it is stored and finished (log,
    comment, notifications) after; approvals are settled."""

    def __init__(
        self,
        workflow: ResolvedWorkflow,
        doctype: str,
        existing: dict[str, Any],
        transition: ActiveTransition | None,
    ) -> None:
        self._workflow = workflow
        self._doctype = doctype
        self._existing = existing
        self._transition = transition

    @contextmanager
    def active(self) -> Generator[None]:
        if self._transition is None:
            yield
            return
        token = _active.set(self._transition)
        try:
            yield
        finally:
            _active.reset(token)

    async def finish(self, result: dict[str, Any], user: str, session: Any) -> None:
        moved = await approval_rounds.after_update(
            self._workflow, self._doctype, self._existing, result, user
        )
        if moved is not None:
            result.update(moved)
        if self._transition is not None:
            await workflow_engine.finish_transition(self._transition, result, user, session)


async def _collecting(doctype: str) -> ResolvedWorkflow | None:
    """The DocType's workflow, when it has transitions that collect approvals."""
    workflow = await get_active_workflow(doctype)
    if workflow is None or not any(map(approvals.needs_approvals, workflow.transitions)):
        return None
    return workflow


class WorkflowExtension(WriteExtension):
    """The state moves only by transitions; ``edit_roles`` govern edits and deletes;
    ``required_on_final`` fields are filled in a final state."""

    name = "workflow"

    async def prepare_insert(
        self, dt: Any, data: dict[str, Any], row: dict[str, Any], user: str
    ) -> None:
        workflow = await get_active_workflow(dt.name)
        if not workflow:
            return
        await check_create(dt.name, data, user)
        sf = workflow.state_field
        if sf in data:
            row[sf] = data[sf]
        initial = next((s for s in workflow.states if s.is_initial), None)
        if initial and row.get(sf) in (None, "", initial.state):
            row[sf] = initial.state
            # The state's update_field belongs to the workflow like the state
            # itself: a duplicated published page must not stay published.
            target = dt.get_field(initial.update_field or "")
            if target is not None and (target.fieldname not in data or not is_exempt(user)):
                row[target.fieldname] = target.coerce(initial.update_value)

    async def begin_update(
        self, doctype: str, existing: dict[str, Any], data: dict[str, Any], user: str
    ) -> UpdateScope | None:
        transition = await check_update(doctype, existing, data, user)
        workflow = await get_active_workflow(doctype)
        if workflow is None or (transition is None and not await _collecting(doctype)):
            return None
        return _WorkflowScope(workflow, doctype, existing, transition)

    async def before_store(
        self, dt: Any, row: dict[str, Any], session: Any, existing: dict[str, Any] | None = None
    ) -> None:
        if workflow := await _collecting(dt.name):
            user = require_session_user()
            await approval_rounds.before_store(workflow, dt.name, existing, row, user)

    async def after_write(
        self, event: str, session: Any, doctype: str, row: dict[str, Any]
    ) -> None:
        if event == "after_insert" and (workflow := await _collecting(doctype)):
            await approval_rounds.after_insert(workflow, doctype, row)

    async def renamed(self, doctype: str, old_id: str, new_id: str) -> None:
        await approvals.rename_approvals(doctype, old_id, new_id)

    async def check_delete(self, doctype: str, existing: dict[str, Any], user: str) -> None:
        await check_delete(doctype, existing, user)

    async def validation_errors(
        self, dt: Any, data: dict[str, Any], existing: dict[str, Any] | None
    ) -> list[str]:
        return await final_state_errors(dt, data, existing)


class WebsiteExtension(WriteExtension):
    """A web-view document gets a route slug of its title."""

    name = "website"

    async def before_store(
        self, dt: Any, row: dict[str, Any], session: Any, existing: dict[str, Any] | None = None
    ) -> None:
        await fill_route(dt, row, session)


class WebhookExtension(WriteExtension):
    """Outgoing webhooks after a document is written."""

    name = "webhooks"

    async def after_write(
        self, event: str, session: Any, doctype: str, row: dict[str, Any]
    ) -> None:
        if notifications_muted():
            return
        await webhook_service.fire(session, event, doctype, row)


class ActivityExtension(WriteExtension):
    """The activity feed and followers learn which fields an update changed."""

    name = "activity"

    async def changes_recorded(
        self,
        *,
        session: Any,
        engine: Any,
        doctype: str,
        doc_id: str,
        dt: Any,
        changed_fields: list[str],
        user: str,
    ) -> None:
        try:
            with rebound(session, engine):
                await record_activity(
                    doctype,
                    doc_id,
                    "Update",
                    user=user,
                    details={"changed_fields": changed_fields} if changed_fields else None,
                )
        except Exception:
            log.warning("activity_log.update_failed", doctype=doctype, doc_id=doc_id)
        try:
            await notify_followers_of_update(
                session=session,
                doctype=doctype,
                doc_id=doc_id,
                dt=dt,
                changed_fields=changed_fields,
                actor_email=user,
            )
        except Exception:
            log.exception("follow.update_notify_failed", doctype=doctype, doc_id=doc_id)


class RealtimeExtension(WriteExtension):
    """Progress of a long-running document goes to its open forms."""

    name = "realtime"

    async def doc_progress(self, doctype: str, doc_id: str, payload: dict[str, Any]) -> None:
        await manager.broadcast_doc(doctype, doc_id, "import_progress", payload)


class ServerScriptExtension(WriteExtension):
    """DocType Event server scripts of the events that come before the write
    (``validate``, ``before_insert``, ``before_save``, ``before_delete``): they
    see the document about to be stored, may change it, and their
    ``grunt.throw()`` - or any error - refuses the write. The ``after_*`` and
    ``on_transition`` scripts run on the event bus (:mod:`grunt.core_events`).
    """

    name = "server_scripts"

    async def lifecycle_hook(
        self, hook: str, doctype: str, doc: dict[str, Any], session: Any
    ) -> None:
        if hook not in BLOCKING_SCRIPT_EVENTS:
            return
        results = await server_script_runner.run_doctype_event(
            session=session,
            doctype=doctype,
            event=hook,
            doc=doc,
            user=session_user() or "",
            stop_on_error=True,
        )
        if results and not results[-1].success:
            throw(results[-1].error, code="VALIDATION_ERROR")


BLOCKING_SCRIPT_EVENTS = frozenset({"validate", "before_insert", "before_save", "before_delete"})


class LinkedRecordsExtension(WriteExtension):
    """Contacts / addresses (:mod:`grunt.contacts.links`): a deleted document's
    links go, and a record left without any link goes with them - one delete
    or a bulk one alike."""

    name = "linked_records"

    async def after_write(
        self, event: str, session: Any, doctype: str, row: dict[str, Any]
    ) -> None:
        if event == "after_delete" and row.get("name"):
            await drop_links(session, doctype, [str(row["name"])])


for _extension in (
    WorkflowExtension(),
    WebsiteExtension(),
    WebhookExtension(),
    ActivityExtension(),
    RealtimeExtension(),
    ServerScriptExtension(),
    LinkedRecordsExtension(),
):
    register(_extension)
