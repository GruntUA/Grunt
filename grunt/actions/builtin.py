"""Built-in document actions shipped with core.

Generic, DocType-agnostic (``doctypes=["*"]``) - they stay invisible until an
admin binds one from a DocType's **Actions** tab. Handy as ready-made buttons
and as worked examples of the ``@doc_action`` contract.

`run()` guarantees ``doc["doctype"]`` and ``doc["name"]`` are always set.
"""

from typing import Any

from grunt.actions.registry import doc_action
from grunt.activity.doctypes.DeletedDocument.deleted_document import restore
from grunt.errors import forbidden, throw
from grunt.i18n import _
from grunt.local import session_user
from grunt.metadata.registry import doctype_registry
from grunt.permissions.roles import role_access
from grunt.reports.delivery import send_report_now
from grunt.standard_records import reset as reset_standard_record
lazy from grunt.automation.runner import cancel_run
lazy from grunt.document.api import documents
lazy from grunt.webpush.doctypes.PushSubscription.push_subscription import PushSubscription
lazy from grunt.webpush.service import PushUnavailableError, webpush_service


@doc_action(
    "core.duplicate",
    label="Duplicate",
    doctypes=["*"],
    icon="copy",
    variant="outline",
)
async def duplicate(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Create a fresh copy of the current document."""
    copy = await documents.copy_doc(doc["doctype"], doc["name"])
    return {"message": _("Copy created: %(name)s") % {"name": copy["name"]}, "refresh": False}


@doc_action(
    "core.recalc",
    label="Recalculate",
    doctypes=["*"],
    icon="refresh-cw",
    variant="outline",
    confirm="Re-save the document? Formulas are recalculated and validate/before_save hooks run.",
)
async def recalc(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Re-save with no field changes so formulas and save-time hooks re-run.

    A validation error in the controller propagates to the client as-is.
    """
    await documents.save_doc(doc["doctype"], doc["name"], {})
    return {"message": _("Document re-saved; formulas and hooks recalculated"), "refresh": True}


@doc_action(
    "core.copy_reference",
    label="Copy link",
    doctypes=["*"],
    icon="link",
    variant="ghost",
)
async def copy_reference(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Return a ``DocType/name`` reference string for the client to copy."""
    ref = f"{doc['doctype']}/{doc['name']}"
    return {"message": ref, "refresh": False, "copy": ref}


@doc_action(
    "core.auto_repeat",
    label="Repeat",
    doctypes=["*"],
    icon="repeat",
    variant="outline",
    fields=[
        {
            "fieldname": "frequency",
            "label": "Frequency",
            "fieldtype": "Select",
            "options": "Daily\nWeekly\nMonthly\nQuarterly\nHalf-yearly\nYearly",
            "default": "Monthly",
            "required": True,
        },
        {"fieldname": "start_date", "label": "Start date", "fieldtype": "Date", "required": True},
        {"fieldname": "end_date", "label": "End date", "fieldtype": "Date"},
    ],
)
async def auto_repeat(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Create an AutoRepeat rule that copies this document on a schedule."""
    rule = await documents.new_doc(
        "AutoRepeat",
        {
            "reference_doctype": doc["doctype"],
            "reference_document": doc["name"],
            "frequency": args.get("frequency") or "Monthly",
            "start_date": args.get("start_date"),
            "end_date": args.get("end_date") or None,
        },
    )
    return {
        "message": _("Auto repeat %(rule)s created, next copy on %(date)s")
        % {"rule": rule.name, "date": rule.next_schedule_date},
        "refresh": False,
    }


@doc_action(
    "trash.restore",
    label="Restore",
    doctypes=["DeletedDocument"],
    icon="undo-2",
    variant="success",
    perm="grunt.restore_deleted",
)
async def trash_restore(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Recreate the deleted document from its snapshot, keeping the original id."""
    restored = await restore(doc["name"])
    return {"message": _("Restored: %(name)s") % {"name": restored["name"]}, "refresh": True}


@doc_action(
    "trash.restore_as_copy",
    label="Restore with a new ID",
    doctypes=["DeletedDocument"],
    icon="copy-plus",
    variant="outline",
    perm="grunt.restore_deleted",
)
async def trash_restore_as_copy(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Restore even when the original id is taken - a fresh id is generated."""
    restored = await restore(doc["name"], allow_rename=True)
    return {"message": _("Restored as: %(name)s") % {"name": restored["name"]}, "refresh": True}


@doc_action(
    "automation.cancel_run",
    label="Cancel the wait",
    doctypes=["AutomationRun"],
    icon="circle-stop",
    variant="outline",
    roles=["System Manager"],
    confirm="Cancel this run? The steps after the wait will not run.",
)
async def automation_cancel_run(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Stop a run waiting on a "Wait" step - the rest of its steps never run."""
    if not await cancel_run(doc["name"], session_user() or ""):
        throw(_("The run is not waiting"), "VALIDATION_ERROR")
    return {"message": _("The run is cancelled"), "refresh": True}


async def _set_todo_status(name: str, status: str) -> dict[str, Any]:
    """Flip a ToDo's status through the controller (stamps + notifications run)."""
    await documents.save_doc("ToDo", name, {"status": status})
    return {"refresh": True}


@doc_action(
    "todo.complete",
    label="Mark as done",
    doctypes=["ToDo"],
    icon="check",
    variant="success",
)
async def todo_complete(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Close the task - the controller stamps completed_on/by and pings the assigner."""
    return {**await _set_todo_status(doc["name"], "Closed"), "message": _("Task completed")}


@doc_action(
    "todo.cancel",
    label="Cancel",
    doctypes=["ToDo"],
    icon="x",
    variant="ghost",
    confirm="Cancel the task?",
)
async def todo_cancel(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Cancel the task without marking it done."""
    return {**await _set_todo_status(doc["name"], "Cancelled"), "message": _("Task cancelled")}


@doc_action(
    "todo.reopen",
    label="Reopen",
    doctypes=["ToDo"],
    icon="undo-2",
    variant="outline",
)
async def todo_reopen(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Reopen a closed/cancelled task - the controller clears the completion stamp."""
    return {**await _set_todo_status(doc["name"], "Open"), "message": _("Task reopened")}


@doc_action(
    "report.send_now",
    label="Send now",
    doctypes=["Report"],
    icon="send",
    variant="outline",
    requires="write",
    confirm="Send the report to its recipients now?",
)
async def report_send_now(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Email the report to its scheduled recipients right away."""
    sent = await send_report_now(doc["name"])
    return {
        "message": _("Report queued for %(count)s recipients") % {"count": sent},
        "refresh": True,
    }


@doc_action(
    "core.reset_standard",
    label="Reset to standard",
    doctypes=["*"],
    icon="rotate-ccw",
    variant="outline",
    requires="write",
    confirm="Discard the changes made on this site and take the app's version?",
)
async def reset_standard(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """A customized standard record back to its app's files (``standard_records.reset``).

    The reset writes every field the files hold, as the system - so only a
    writer for whom no field of this DocType is hidden or read-only may run
    it: anyone else would change fields through it they may not change."""
    access = await role_access(await _meta(doc["doctype"]), session_user())
    if access.hidden_fields or access.readonly_fields:
        raise forbidden(_("Not permitted to run this action"))
    if not await reset_standard_record(doc["doctype"], doc["name"]):
        return {"message": _("The app ships no such record"), "refresh": False}
    return {"message": _("Restored the app's version"), "refresh": True}


async def _meta(doctype: str) -> Any:
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        raise forbidden(_("Not permitted to run this action"))
    return meta


# Dialog shared by the push actions below.
_PUSH_DIALOG_FIELDS = [
    {
        "fieldname": "title",
        "label": "Title",
        "fieldtype": "Data",
        "default": "Test notification",
        "required": True,
    },
    {
        "fieldname": "body",
        "label": "Message",
        "fieldtype": "Data",
        "default": "Push notifications work in this browser.",
    },
    {
        "fieldname": "url",
        "label": "Open on click",
        "fieldtype": "Data",
        "default": "/",
        "description": "Path inside the app, e.g. /app/home",
    },
]


@doc_action(
    "webpush.test",
    label="Send test notification",
    doctypes=["PushSubscription"],
    icon="bell-ring",
    variant="outline",
    fields=_PUSH_DIALOG_FIELDS,
)
async def webpush_test(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Push a test message to this one browser subscription and report the outcome."""

    sub = await PushSubscription.get_doc(doc["name"])
    result = await webpush_service.send_test(
        sub.data,
        title=args.get("title") or _("Test notification"),
        body=args.get("body") or "",
        url=args.get("url") or "/",
    )
    if result.expired:
        throw(
            _("The browser no longer accepts this subscription (HTTP %(status)s); deleted it")
            % {"status": result.status},
            code="PUSH_EXPIRED",
        )
    if not result.ok:
        status = f"HTTP {result.status}: " if result.status else ""
        throw(
            _("Push service rejected the message: %(error)s") % {"error": status + result.error},
            code="PUSH_FAILED",
        )
    return {"message": _("Test notification sent"), "refresh": False}


@doc_action(
    "webpush.send_to_user",
    label="Send push notification",
    doctypes=["User"],
    icon="bell-ring",
    variant="outline",
    perm="grunt.manage_users",
    # Same dialog, but a real message to a person - no test-text defaults.
    fields=[
        {k: v for k, v in f.items() if f["fieldname"] == "url" or k != "default"}
        for f in _PUSH_DIALOG_FIELDS
    ],
)
async def webpush_send_to_user(doc: dict[str, Any], *, args: dict[str, Any]) -> dict[str, Any]:
    """Push a message to every browser this user subscribed from (admin tool)."""

    try:
        results = await webpush_service.send_to_user(
            doc["name"],
            title=args.get("title") or _("Test notification"),
            body=args.get("body") or "",
            url=args.get("url") or "/",
        )
    except PushUnavailableError as exc:
        throw(str(exc), code="PUSH_UNAVAILABLE")
    if not results:
        throw(
            _("The user has not enabled push notifications in any browser"),
            code="NO_PUSH_SUBSCRIPTIONS",
        )
    sent = sum(r.ok for r in results)
    expired = sum(r.expired for r in results)
    failed = [r for r in results if not r.ok and not r.expired]
    if not sent:
        detail = failed[0].error if failed else _("all subscriptions have expired")
        throw(_("Push was not delivered: %(error)s") % {"error": detail}, code="PUSH_FAILED")
    message = _("Sent to %(sent)s of %(total)s browsers") % {"sent": sent, "total": len(results)}
    if expired:
        message += ". " + _("Expired subscriptions removed: %(n)s") % {"n": expired}
    return {"message": message, "refresh": False}
