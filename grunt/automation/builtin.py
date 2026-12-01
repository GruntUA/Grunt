"""The core's automation steps.

Each one either does a small thing itself (change fields, create a document,
add to a number) or hands the work to what the framework already has - a
``Notification`` / ``OutgoingWebhook`` with the event ``automation``, the
assignment service, a ``ServerScript`` of type ``Automation``, a registered
document action - so there is one place to configure each of those.

A handler runs as the run's user (:mod:`grunt.automation.runner`): what it
reads and writes goes through that user's rights.
"""

import json
from typing import Any

from grunt.automation.steps import (
    DEFAULT_WAIT_UNIT,
    WAIT,
    WAIT_UNITS,
    StepContext,
    StepError,
    automation_step,
    wait_delta,
)
from grunt.db.api import GruntDB
from grunt.i18n import N_, _
from grunt.local import require_session, session_roles
from grunt.metadata.registry import doctype_registry
lazy from grunt.actions import authorize
lazy from grunt.actions.registry import get_doc_action
lazy from grunt.assignment.service import assignment_service
lazy from grunt.document.api import documents
lazy from grunt.notification import rules as notification_rules
lazy from grunt.scripting.server_script import server_script_runner
lazy from grunt.webhook.doctypes.OutgoingWebhook.outgoing_webhook import OutgoingWebhook
lazy from grunt.webhook.service import webhook_service

_db = GruntDB()  # stateless: reads through the context's session

AUTOMATION_EVENT = "automation"
NUMERIC = ("Int", "Float", "Currency", "Percent")
# Kinds of "Assign to" - the notification rules resolve them to people.
ASSIGN_KINDS = ("User", "Role", "User group", "Document field")


def _doc_of(ctx: StepContext) -> dict[str, Any]:
    if not ctx.doc or not ctx.doctype or not ctx.doc.get("name"):
        raise StepError(_("This step needs a document"))
    return ctx.doc


async def _fields_error(doctype: str | None, names: list[str]) -> None:
    """Raise when a name in *names* is not a field of *doctype*."""
    if not doctype:
        return
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        raise StepError(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
    unknown = [n for n in names if meta.get_field(n) is None]
    if unknown:
        raise StepError(
            _("%(doctype)s has no fields: %(fields)s")
            % {"doctype": doctype, "fields": ", ".join(unknown)}
        )


def _values(params: dict[str, Any]) -> dict[str, Any]:
    values = params.get("values") or {}
    if isinstance(values, str):
        try:
            values = json.loads(values)
        except ValueError as exc:
            raise StepError(_("Field values are not JSON: %(error)s") % {"error": exc}) from exc
    if not isinstance(values, dict):
        raise StepError(_("Field values must be an object {field: value}"))
    return values


# -- Change fields ------------------------------------------------------------


async def _check_set_values(params: dict[str, Any], doctype: str | None) -> None:
    await _fields_error(doctype, list(_values(params)))


@automation_step(
    "core.set_values",
    label=N_("Change fields"),
    description=N_("Save the document with new values - validation and its events run as usual"),
    params=[
        {
            "fieldname": "values",
            "label": N_("Field values"),
            "fieldtype": "JSON",
            "control": "field_values",
            "templatable": True,
            "required": True,
        }
    ],
    validate=_check_set_values,
)
async def set_values(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doc = _doc_of(ctx)
    values = _values(params)
    saved = await documents.save_doc(str(ctx.doctype), str(doc["name"]), values)
    ctx.doc = dict(saved)
    return {"message": _("Changed: %(fields)s") % {"fields": ", ".join(values)}}


# -- Create a document --------------------------------------------------------


async def _check_create(params: dict[str, Any], doctype: str | None) -> None:
    await _fields_error(str(params.get("doctype") or ""), list(_values(params)))


@automation_step(
    "core.create_document",
    label=N_("Create a document"),
    description=N_("Insert a new document; later steps see its name as steps[N].name"),
    needs_doc=False,
    params=[
        {
            "fieldname": "doctype",
            "label": N_("Document type"),
            "fieldtype": "Link",
            "options": "DocType",
            "required": True,
        },
        {
            "fieldname": "values",
            "label": N_("Field values"),
            "fieldtype": "JSON",
            "control": "field_values",
            "doctype_param": "doctype",
            "templatable": True,
        },
    ],
    validate=_check_create,
)
async def create_document(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doctype = str(params["doctype"])
    created = await documents.new_doc(doctype, _values(params))
    return {
        "message": _("Created %(doctype)s %(name)s") % {"doctype": doctype, "name": created.name},
        "output": {"doctype": doctype, "name": created.name},
    }


# -- Add to a number ----------------------------------------------------------


async def _check_increment(params: dict[str, Any], doctype: str | None) -> None:
    field = str(params.get("field") or "")
    await _fields_error(doctype, [field])
    meta = await doctype_registry.get_meta(doctype) if doctype else None
    fdef = meta.get_field(field) if meta else None
    if fdef is not None and fdef.fieldtype not in NUMERIC:
        raise StepError(_("“%(field)s” is not a number field") % {"field": field})


@automation_step(
    "core.increment",
    label=N_("Add to a number"),
    description=N_("Add an amount to a number field of the document (negative - subtract)"),
    params=[
        {
            "fieldname": "field",
            "label": N_("Field"),
            "fieldtype": "Data",
            "control": "field",
            "fieldtypes": list(NUMERIC),
            "required": True,
        },
        {"fieldname": "amount", "label": N_("By how much"), "fieldtype": "Float", "default": 1},
    ],
    validate=_check_increment,
)
async def increment(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doc = _doc_of(ctx)
    field = str(params["field"])
    raw = params.get("amount")
    try:
        amount = 1.0 if raw in (None, "") else float(raw)
    except (TypeError, ValueError) as exc:
        raise StepError(_("“By how much” is not a number")) from exc
    current = await documents.get_doc(str(ctx.doctype), str(doc["name"]))
    old = current.get(field) or 0
    new = old + (int(amount) if isinstance(old, int) and amount.is_integer() else amount)
    saved = await documents.save_doc(str(ctx.doctype), str(doc["name"]), {field: new})
    ctx.doc = dict(saved)
    return {"message": f"{field}: {old} → {new}", "output": {"value": new}}


# -- Send a notification ------------------------------------------------------


async def _check_notification(params: dict[str, Any], doctype: str | None) -> None:
    rule = await _db.get_value(
        "Notification",
        str(params.get("notification") or ""),
        ["event", "ref_doctype"],
        as_dict=True,
    )
    if rule is None:
        raise StepError(
            _("Notification “%(name)s” not found") % {"name": params.get("notification")}
        )
    if rule.event != AUTOMATION_EVENT:
        raise StepError(_("The notification's event must be “automation”"))
    if rule.ref_doctype and doctype and rule.ref_doctype != doctype:
        raise StepError(_("The notification is about %(doctype)s") % {"doctype": rule.ref_doctype})


@automation_step(
    "core.notify",
    label=N_("Send a notification"),
    description=N_(
        "Run a notification rule with the event “automation”: its recipients, text and channels"
    ),
    params=[
        {
            "fieldname": "notification",
            "label": N_("Notification"),
            "fieldtype": "Link",
            "options": "Notification",
            "link_filters": {"event": AUTOMATION_EVENT},
            "required": True,
        }
    ],
    validate=_check_notification,
)
async def notify(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doc = _doc_of(ctx)
    rows = await _db.get_all("Notification", filters={"name": params["notification"]}, limit=1)
    if not rows:
        raise StepError(_("Notification “%(name)s” not found") % {"name": params["notification"]})
    rule = rows[0]
    if not rule.is_enabled:
        return {"message": _("The notification is turned off")}
    reached = await notification_rules.run(
        require_session(),
        rule,
        str(ctx.doctype),
        dict(doc),
        actor=ctx.user,
        event=AUTOMATION_EVENT,
        extra={"before": ctx.before or {}},
    )
    return {
        "message": _("Notified: %(count)s") % {"count": reached},
        "output": {"notified": reached},
    }


# -- Call a webhook -----------------------------------------------------------


async def _check_webhook(params: dict[str, Any], doctype: str | None) -> None:
    wh = await _db.get_value(
        "OutgoingWebhook", str(params.get("webhook") or ""), ["event", "doctype_name"], as_dict=True
    )
    if wh is None:
        raise StepError(_("Webhook “%(name)s” not found") % {"name": params.get("webhook")})
    if wh.event != AUTOMATION_EVENT:
        raise StepError(_("The webhook's event must be “automation”"))
    if doctype and wh.doctype_name != doctype:
        raise StepError(_("The webhook is about %(doctype)s") % {"doctype": wh.doctype_name})


@automation_step(
    "core.webhook",
    label=N_("Call a webhook"),
    description=N_(
        "Queue an outgoing webhook with the event “automation”: sent after the run, retried, logged"
    ),
    params=[
        {
            "fieldname": "webhook",
            "label": N_("Webhook"),
            "fieldtype": "Link",
            "options": "OutgoingWebhook",
            "link_filters": {"event": AUTOMATION_EVENT},
            "required": True,
        }
    ],
    validate=_check_webhook,
)
async def call_webhook(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doc = _doc_of(ctx)
    rows = await _db.get_all(OutgoingWebhook, filters={"name": params["webhook"]}, limit=1)
    if not rows:
        raise StepError(_("Webhook “%(name)s” not found") % {"name": params["webhook"]})
    wh = rows[0]
    if not wh.is_enabled:
        return {"message": _("The webhook is turned off")}
    queued = await webhook_service.queue_one(
        require_session(), wh, AUTOMATION_EVENT, str(ctx.doctype), dict(doc)
    )
    if not queued:
        return {"message": _("Not sent: the webhook's condition or template (see Webhook Log)")}
    return {"message": _("Queued")}


# -- Assign -------------------------------------------------------------------


def _check_assign(params: dict[str, Any], doctype: str | None) -> None:
    kind = params.get("assign_to")
    target = {"User": "user", "Role": "role", "User group": "user_group", "Document field": "field"}
    if kind not in target:
        raise StepError(_("Choose whom to assign"))
    if not params.get(target[kind]):
        raise StepError(_("Assign to %(kind)s: choose whom it means") % {"kind": _(kind)})


@automation_step(
    "core.assign",
    label=N_("Assign"),
    description=N_(
        "Create a task (ToDo) on the document for a user, a role's holders, a group "
        "or the user in a field"
    ),
    params=[
        {
            "fieldname": "assign_to",
            "label": N_("Assign to"),
            "fieldtype": "Select",
            "options": "\n".join(ASSIGN_KINDS),
            "translatable": True,
            "required": True,
        },
        {
            "fieldname": "user",
            "label": N_("User"),
            "fieldtype": "Link",
            "options": "User",
            "depends_on": {"assign_to": "User"},
        },
        {
            "fieldname": "role",
            "label": N_("Role"),
            "fieldtype": "Link",
            "options": "Role",
            "depends_on": {"assign_to": "Role"},
        },
        {
            "fieldname": "user_group",
            "label": N_("User group"),
            "fieldtype": "Link",
            "options": "UserGroup",
            "depends_on": {"assign_to": "User group"},
        },
        {
            "fieldname": "field",
            "label": N_("Field"),
            "fieldtype": "Data",
            "control": "field",
            "fieldtypes": ["Link", "Data"],
            "depends_on": {"assign_to": "Document field"},
            "description": N_("A field holding a user, e.g. manager"),
        },
        {
            "fieldname": "description",
            "label": N_("Task"),
            "fieldtype": "Data",
            "templatable": True,
        },
    ],
    validate=_check_assign,
)
async def assign(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doc = _doc_of(ctx)
    kind = params["assign_to"]
    row = {
        "kind": kind,
        "user": params.get("user"),
        "role": params.get("role"),
        "user_group": params.get("user_group"),
        "field": params.get("field"),
    }
    emails = await notification_rules.resolve_recipients(
        {"recipients": [row], "notify_actor": True}, str(ctx.doctype), dict(doc), ctx.user
    )
    if not emails:
        raise StepError(_("Nobody to assign"))
    assigned = [
        email
        for email in emails
        if await assignment_service.create_todo(
            str(ctx.doctype), doc, email, description=params.get("description") or None
        )
    ]
    message = (
        _("Assigned: %(users)s") % {"users": ", ".join(assigned)}
        if assigned
        else _("Already assigned")
    )
    return {"message": message, "output": {"assigned": assigned}}


# -- Run a server script ------------------------------------------------------


async def _check_script(params: dict[str, Any], doctype: str | None) -> None:
    script = await _db.get_value("ServerScript", str(params.get("script") or ""), "script_type")
    if script is None:
        raise StepError(_("Server script “%(name)s” not found") % {"name": params.get("script")})
    if script != "Automation":
        raise StepError(_("The server script's type must be “Automation”"))


@automation_step(
    "core.server_script",
    label=N_("Run a server script"),
    description=N_(
        "A server script of type “Automation”; what it puts in grunt.response is the step's output"
    ),
    needs_doc=False,
    params=[
        {
            "fieldname": "script",
            "label": N_("Server script"),
            "fieldtype": "Link",
            "options": "ServerScript",
            "link_filters": {"script_type": "Automation"},
            "required": True,
        }
    ],
    validate=_check_script,
)
async def run_script(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    rows = await _db.get_all("ServerScript", filters={"name": params["script"]}, limit=1)
    if not rows:
        raise StepError(_("Server script “%(name)s” not found") % {"name": params["script"]})
    script = rows[0]
    if not script.is_enabled:
        return {"message": _("The server script is turned off")}
    result = await server_script_runner.execute(
        script.script,
        doc=dict(ctx.doc or {}),
        session=require_session(),
        extra_context={"before": ctx.before or {}, "steps": ctx.steps, "trigger": ctx.trigger},
        user_email=ctx.user,
        user_roles=session_roles(),
    )
    if not result.success:
        raise StepError(result.error or _("The server script failed"))
    return {"message": (result.output or "").strip()[:1000], "output": result.response or None}


# -- Run a document action ----------------------------------------------------


def _action_args(params: dict[str, Any]) -> dict[str, Any]:
    args = params.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError as exc:
            raise StepError(_("Arguments are not JSON: %(error)s") % {"error": exc}) from exc
    if not isinstance(args, dict):
        raise StepError(_("Arguments must be an object"))
    return args


def _check_action(params: dict[str, Any], doctype: str | None) -> None:
    spec = get_doc_action(str(params.get("action") or ""))
    if spec is None:
        raise StepError(
            _("Action “%(action)s” is not registered") % {"action": params.get("action")}
        )
    if not spec.matches(doctype):
        raise StepError(
            _("Action “%(action)s” is not for %(doctype)s")
            % {"action": spec.key, "doctype": doctype}
        )
    _action_args(params)


@automation_step(
    "core.doc_action",
    label=N_("Run a document action"),
    description=N_(
        "A document action registered in code (the buttons of the Actions tab), with its arguments"
    ),
    params=[
        {
            "fieldname": "action",
            "label": N_("Action"),
            "fieldtype": "Data",
            "control": "doc_action",
            "required": True,
        },
        {
            "fieldname": "args",
            "label": N_("Arguments"),
            "fieldtype": "JSON",
            "control": "action_args",
            "templatable": True,
        },
    ],
    validate=_check_action,
    # An app's code - it may call out to a remote server a rollback can't take back.
    trial_safe=False,
)
async def doc_action(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    doc = _doc_of(ctx)
    spec = get_doc_action(str(params["action"]))
    if spec is None:
        raise StepError(_("Action “%(action)s” is not registered") % {"action": params["action"]})
    meta = await doctype_registry.get_meta(str(ctx.doctype))
    current = await authorize(spec, meta, str(doc["name"]))
    result = await spec.run(current, args=_action_args(params))
    if isinstance(result, str):
        return {"message": result}
    if isinstance(result, dict):
        return {"message": str(result.get("message") or ""), "output": result}
    return {"message": ""}


# -- Wait ---------------------------------------------------------------------


def _check_wait(params: dict[str, Any], doctype: str | None) -> None:
    wait_delta(params)


@automation_step(
    WAIT,
    label=N_("Wait"),
    description=N_(
        "Pause the run: the next steps run after the wait, if the document still exists "
        "and - unless turned off - the automation's condition still holds"
    ),
    needs_doc=False,
    params=[
        {
            "fieldname": "amount",
            "label": N_("How long"),
            "fieldtype": "Int",
            "required": True,
        },
        {
            "fieldname": "unit",
            "label": N_("Unit"),
            "fieldtype": "Select",
            "options": "\n".join(WAIT_UNITS),
            "translatable": True,
            "default": DEFAULT_WAIT_UNIT,
        },
        {
            "fieldname": "recheck_condition",
            "label": N_("Check the condition again"),
            "fieldtype": "Check",
            "default": 1,
            "description": N_("After the wait, go on only if the automation's condition holds"),
        },
    ],
    validate=_check_wait,
)
async def wait(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    # The runner pauses the run on this step; it never calls the handler.
    raise StepError(_("The wait step is run by the automation runner"))
