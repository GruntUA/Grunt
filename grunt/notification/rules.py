"""Running a ``Notification`` rule against a document.

A rule says *when* (its event + condition), *who* (``recipients`` rows -
:class:`~grunt.notification.doctypes.NotificationRecipient`), *what* (Jinja
subject and message) and *how* (``channels`` rows, each optionally with its
own text). :func:`run` resolves all that and hands the result to the
dispatcher (:func:`grunt.notification.delivery.deliver`).
"""

import json
from collections.abc import Iterable
from typing import Any

from jinja2 import TemplateError
from sqlalchemy.ext.asyncio import AsyncSession
lazy from jinja2.sandbox import SandboxedEnvironment

import grunt.outbox as outbox
from grunt.auth.addresses import addresses_of
from grunt.db.api import db
from grunt.i18n import _, use_language
from grunt.i18n.jinja import install as install_i18n
from grunt.local import system_context
from grunt.log import log
from grunt.notification import delivery_log
from grunt.notification.channels import Message, desk_url
from grunt.notification.delivery import deliver
from grunt.utils.attr_dict import AttrDict
from grunt.utils.undefined import RowUndefined
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.permissions.groups import group_users
lazy from grunt.permissions.scopes import holders_for
lazy from grunt.print.pdf import document_pdf
lazy from grunt.print.renderer import render_print_html
lazy from grunt.site.manager import current_site
lazy from grunt.storage.files import read as read_file
lazy from grunt.webhook.service import deliver_webhook
lazy from grunt.workflow.actors import next_actors, state_label

# Attached files of a document - at most this much in all (mail servers refuse more).
MAX_ATTACH_BYTES = 10 * 1024 * 1024
WEBHOOK = "webhook"

RECIPIENT_DOCTYPE = "NotificationRecipient"
CHANNEL_DOCTYPE = "NotificationChannel"

_env: SandboxedEnvironment | None = None


def _jinja() -> SandboxedEnvironment:
    """A sandbox: a rule is written in the desk - no ``__`` attributes, no unsafe calls."""
    global _env
    if _env is None:
        # An empty field prints nothing, not "None".
        _env = SandboxedEnvironment(
            autoescape=False,
            enable_async=True,
            finalize=lambda v: "" if v is None else v,
            undefined=RowUndefined,
        )
        install_i18n(_env)
    return _env


async def render(template: str, context: dict[str, Any]) -> str:
    """Render a rule's Jinja *template*; a broken one is logged and returned as is."""
    if not template or ("{{" not in template and "{%" not in template):
        return template or ""
    try:
        return await _jinja().from_string(template).render_async(**context)
    except TemplateError, ValueError, TypeError, AttributeError:
        log.warning("notification.template_failed", template=template[:200], exc_info=True)
        return template


async def render_strict(template: str, context: dict[str, Any]) -> str:
    """:func:`render` that raises - for callers where a broken template must
    fail the work, not be sent as is (an automation step)."""
    if not template or ("{{" not in template and "{%" not in template):
        return template or ""
    return await _jinja().from_string(template).render_async(**context)


async def check_template(template: str) -> str | None:
    """The syntax error in *template*, or None - for the rule form's validation."""
    try:
        _jinja().parse(template or "")
    except TemplateError as exc:
        return str(exc)
    return None


def eval_condition(condition: str | None, doc: dict[str, Any], user: str) -> bool:
    """A rule's / a recipient row's Python condition; an error counts as False
    (a typo must not mail everybody)."""
    if not condition or not condition.strip():
        return True
    try:
        from simpleeval import simple_eval

        return bool(simple_eval(condition, names={"doc": _Doc(doc), "user": user}))
    except Exception:  # noqa: BLE001 - any failure of a user-written expression
        log.warning("notification.condition_failed", condition=condition[:200], exc_info=True)
        return False


class _Doc(dict):
    """``doc.field`` as well as ``doc['field']`` / ``doc.get('field')`` in conditions."""

    def __getattr__(self, key: str) -> Any:
        return self.get(key)


async def load_rows(rule: dict[str, Any]) -> dict[str, Any]:
    """*rule* with its ``recipients`` and ``channels`` rows (a raw row lacks them)."""
    if isinstance(rule.get("recipients"), list) and isinstance(rule.get("channels"), list):
        return rule
    name = rule.get("name")
    rows: dict[str, list[AttrDict]] = {}
    for field, doctype in (("recipients", RECIPIENT_DOCTYPE), ("channels", CHANNEL_DOCTYPE)):
        rows[field] = (
            await db.get_all(
                doctype,
                filters={"parent_name": name, "parent_doctype": "Notification"},
                order_by="idx",
                order="asc",
                limit=None,
            )
            if name
            else []
        )
    return {**rule, **rows}


async def _role_users(role: str, doctype: str, doc: dict[str, Any]) -> list[str]:
    """Holders of *role* whose scope covers *doc*."""
    meta = await doctype_registry.get_meta(doctype)
    return await holders_for([role], meta, doc if meta is not None else None)


async def _field_value(doctype: str, doc: dict[str, Any], path: str) -> str | None:
    """``field`` or ``link_field.target_field`` of *doc*."""
    path = (path or "").strip()
    if "." not in path:
        value = doc.get(path)
        return str(value) if value else None
    link_field, target = path.split(".", 1)
    meta = await doctype_registry.get_meta(doctype)
    fdef = meta.get_field(link_field) if meta else None
    if not (fdef and fdef.has_trait("link") and fdef.options and doc.get(link_field)):
        return None
    value = await db.get_value(fdef.options, doc[link_field], target)
    return str(value) if value else None


async def _assignees(doctype: str, doc_id: str) -> list[str]:
    rows = await db.get_all(
        "ToDo",
        filters={
            "reference_doctype": doctype,
            "reference_id": doc_id,
            "status__in": ["Open", "In Progress"],
        },
        fields=["assigned_to"],
        limit=None,
    )
    return [r.assigned_to for r in rows if r.assigned_to]


async def _followers(doctype: str, doc_id: str) -> list[str]:
    rows = await db.get_all(
        "DocFollow",
        filters={"reference_doctype": doctype, "reference_id": doc_id},
        fields=["user"],
        limit=None,
    )
    return [r.user for r in rows if r.user]


async def resolve_recipients(
    rule: dict[str, Any],
    doctype: str,
    doc: dict[str, Any],
    actor: str,
    *,
    event_recipients: Iterable[str] = (),
    extra: dict[str, Any] | None = None,
) -> list[str]:
    """The addresses *rule* notifies about *doc* - without *actor* (a ``User``
    id) unless ``notify_actor``.

    *event_recipients* - who the code that triggered the event names
    (the ``Event recipients`` rows)."""
    found: list[str] = []
    literal: set[str] = set()  # Email rows - addresses, not accounts
    doc_id = str(doc.get("name") or "")
    for row in rule.get("recipients") or []:
        if not eval_condition(row.get("condition"), doc, actor):
            continue
        kind = row.get("kind")
        if kind == "Author":
            found.append(str(doc.get("owner") or ""))
        elif kind == "Role" and row.get("role"):
            found += await _role_users(row["role"], doctype, doc)
        elif kind == "User group" and row.get("user_group"):
            found += await group_users([row["user_group"]])
        elif kind == "User" and row.get("user"):
            found.append(row["user"])
        elif kind == "Document field" and row.get("field"):
            found.append(await _field_value(doctype, doc, row["field"]) or "")
        elif kind == "Email" and row.get("email"):
            literal.add(row["email"].strip())
            found.append(row["email"].strip())
        elif kind == "Assignees" and doc_id:
            found += await _assignees(doctype, doc_id)
        elif kind == "Followers" and doc_id:
            found += await _followers(doctype, doc_id)
        elif kind == "Event recipients":
            found += event_recipients
        elif kind == "Previous actor":
            found.append(str((extra or {}).get("previous") or ""))
        elif kind == "Next actors":
            found += await next_actors(doctype, doc)
    # Accounts (ids) are told at their address; a value that is neither an
    # account nor an address (a field holding a name) is no one.
    values = [v for v in dict.fromkeys(found) if v]
    address = await addresses_of([*values, actor])
    emails = list(dict.fromkeys(address.get(v) or v for v in values if v in address or "@" in v))
    if not rule.get("notify_actor"):
        mine = address.get(actor) or actor
        emails = [e for e in emails if e != mine]
    # A deactivated account is told nothing - wherever its address came from
    # (an old ToDo, a follow, a document field), except an Email row naming it.
    inactive = await _inactive(set(emails) - literal)
    return [e for e in emails if e not in inactive]


async def _inactive(emails: set[str]) -> set[str]:
    if not emails:
        return set()
    rows = await db.get_all(
        "User",
        filters={"email__in": sorted(emails), "is_active": False},
        fields=["email"],
        limit=None,
    )
    return {r.email for r in rows}


async def form_url(doctype: str, doc_id: str) -> str:
    """The document's form - absolute when the site is named by its domain."""
    path = await desk_url(doctype, doc_id) or ""
    site = current_site.get()
    return f"https://{site}{path}" if path and "." in site else path


async def context(
    doctype: str,
    doc: dict[str, Any],
    *,
    event: str,
    actor: str,
    link: tuple[str, str],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """What a rule's templates see (callables in *extra* are not run yet - see
    :func:`_localized`)."""
    actor_name = actor_email = ""
    if actor:
        row = await db.get_value("User", actor, ["full_name", "email"], as_dict=True)
        actor_name = str((row or {}).get("full_name") or actor)
        actor_email = str((row or {}).get("email") or "")
    extra = dict(extra or {})
    for key, label in (("from_state", "from_label"), ("to_state", "to_label")):
        if isinstance(extra.get(key), str):
            extra.setdefault(label, await state_label(doctype, extra[key]))
    return {
        "doc": _Doc(doc),
        "doctype": doctype,
        "event": event,
        "title": await _title(doctype, doc),
        "actor": actor_name,
        "actor_email": actor_email,
        "url": await form_url(*link),
        **extra,
    }


async def _title(doctype: str, doc: dict[str, Any]) -> str:
    """The document's title (its title field, else ``title``, else its name)."""
    field = "name"
    try:
        meta = await doctype_registry.get_meta(doctype) if doctype else None
        if meta is not None:
            field = meta.get_title_field()
            if field == "name" and meta.has_field("title"):
                field = "title"
    except Exception:  # noqa: BLE001, S110 - a title is a nicety
        pass
    return str(doc.get(field) or doc.get("name") or "")


def _action_matches(rule: dict[str, Any], extra: dict[str, Any] | None) -> bool:
    """A transition rule's ``workflow_actions`` (one per line; empty - every one)."""
    wanted = {a.strip() for a in (rule.get("workflow_actions") or "").splitlines() if a.strip()}
    return not wanted or (extra or {}).get("action") in wanted


def _localized(ctx: dict[str, Any]) -> dict[str, Any]:
    """*ctx* with its callables run - inside the recipient's language."""
    return {k: (v() if callable(v) else v) for k, v in ctx.items()}


async def _languages(recipients: list[str]) -> dict[str | None, list[str]]:
    """Recipients grouped by their UI language (None - no preference or no account)."""
    try:
        rows = await db.get_all(
            "User",
            filters={"email__in": sorted(set(recipients))},
            fields=["email", "language"],
            limit=None,
        )
        language = {r["email"]: r.get("language") or None for r in rows}
    except Exception:  # noqa: BLE001 - no language is no reason to stay silent
        log.warning("notification.languages_failed", exc_info=True)
        language = {}
    groups: dict[str | None, list[str]] = {}
    for email in recipients:
        groups.setdefault(language.get(email), []).append(email)
    return groups


async def run(
    session: AsyncSession,
    rule: dict[str, Any],
    doctype: str,
    doc: dict[str, Any],
    *,
    actor: str,
    event: str,
    extra: dict[str, Any] | None = None,
    event_recipients: Iterable[str] = (),
    link: tuple[str, str] | None = None,
) -> int:
    """Run *rule* on *doc*: condition, recipients, text, channels. Returns how
    many recipients a channel reached (0 - the condition said no, nobody to
    tell, or every channel failed).

    *link* - the document the notification opens, when not *doc* itself (a
    task's notification opens the task's document). The text is rendered in
    each recipient's language.
    """
    doc_id = str(doc.get("name") or "")
    link = link if link and link[0] and link[1] else (doctype, doc_id)
    async with system_context(session):
        rule = await load_rows(rule)
        if not eval_condition(rule.get("condition"), doc, actor):
            return 0
        if not _action_matches(rule, extra):
            return 0
        recipients = await resolve_recipients(
            rule, doctype, doc, actor, event_recipients=event_recipients, extra=extra
        )
        if not recipients:
            return 0
        ctx = await context(doctype, doc, event=event, actor=actor, link=link, extra=extra)
        groups = await _languages(recipients)

    base: dict[str, Any] = {
        "ref_doctype": link[0],
        "doc_id": link[1],
        "url": await desk_url(*link),
        "notification": rule.get("name"),
        "mandatory": bool(rule.get("is_mandatory")),
        "event_key": event if rule.get("event") == "code" else None,
    }
    rows = [r for r in rule.get("channels") or [] if r.get("channel")]
    if any(r["channel"] == "email" for r in rows):
        base["attachments"] = await _attachments(session, rule, doctype, doc)
        base["email_account"] = rule.get("email_account") or None
    reached: set[str] = set()
    webhooks = [r for r in rows if r["channel"] == WEBHOOK]
    for language, people in groups.items():
        with use_language(language):
            local = _localized(ctx)
            subject = await render(rule.get("subject_template") or "", local)
            message = await render(rule.get("message_template") or "", local)
            # Channels sharing the rule's text go out together; one with its own text alone.
            shared: list[str] = []
            for row in rows:
                channel = row["channel"]
                if channel == WEBHOOK:
                    continue  # once per notification, below
                if not row.get("subject") and not row.get("message"):
                    shared.append(channel)
                    continue
                own = Message(
                    subject=await render(row["subject"], local) if row.get("subject") else subject,
                    body=await render(row["message"], local) if row.get("message") else message,
                    **base,
                )
                reached |= (await deliver(session, people, own, [channel])).reached
            if shared:
                message_ = Message(subject=subject, body=message, **base)
                reached |= (await deliver(session, people, message_, shared)).reached
    if webhooks:
        # In the site's language, once for everyone.
        local = _localized(ctx)
        subject = await render(rule.get("subject_template") or "", local)
        message = await render(rule.get("message_template") or "", local)
        for row in webhooks:
            if await post_webhook(session, row, rule, subject, message, base, len(recipients)):
                reached.add(f"webhook:{row.get('webhook')}")
    if reached:
        await _set_after(session, rule, doctype, doc)
    return len(reached)


async def _attachments(
    session: AsyncSession, rule: dict[str, Any], doctype: str, doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The email's files: the document as PDF (``attach_print``) and its own
    attached files (``attach_files``, up to :data:`MAX_ATTACH_BYTES` in all).
    A failure leaves the file out, not the notification."""
    files: list[dict[str, Any]] = []
    name = str(doc.get("name") or doctype)
    if rule.get("attach_print"):
        try:
            async with system_context(session):
                html = await render_print_html(doctype, doc, rule.get("print_format") or None)
            files.append(
                {
                    "filename": f"{name}.pdf",
                    "mimetype": "application/pdf",
                    "content": await document_pdf(
                        doctype, doc, html, rule.get("print_format") or None
                    ),
                }
            )
        except Exception:  # noqa: BLE001 - no PDF is no reason to stay silent
            log.exception("notification.attach_print_failed", rule=rule.get("name"))
    if rule.get("attach_files"):
        total = sum(len(f["content"]) for f in files)
        async with system_context(session):
            rows = await db.get_all(
                "File",
                filters={"attached_to_doctype": doctype, "attached_to_id": name},
                fields=["name", "file_name", "content_type", "file_size"],
                order_by="created_at",
                order="asc",
                limit=50,
            )
            for row in rows:
                if total + int(row.file_size or 0) > MAX_ATTACH_BYTES:
                    log.info("notification.attach_files_over_limit", rule=rule.get("name"))
                    break
                try:
                    content = await read_file(row["name"])
                except Exception:  # noqa: BLE001 - a missing blob drops that file only
                    log.warning("notification.attach_file_missing", file=row["name"])
                    continue
                total += len(content)
                files.append(
                    {
                        "filename": row.file_name or row.name,
                        "mimetype": row.content_type or "application/octet-stream",
                        "content": content,
                    }
                )
    return files


async def post_webhook(
    session: AsyncSession,
    row: dict[str, Any],
    rule: dict[str, Any],
    subject: str,
    message: str,
    base: dict[str, Any],
    recipients: int,
) -> bool:
    """Queue one POST of the notification to the row's ``OutgoingWebhook``
    (delivered after the commit, retried by the outbox, logged in WebhookLog)."""
    webhook = row.get("webhook")
    status, reason = "Queued", None
    if not webhook:
        status, reason = "Skipped", _("No webhook chosen for the channel")
    else:
        body = json.dumps(
            {
                "event": "notification",
                "notification": rule.get("name"),
                "subject": subject,
                "message": message,
                "doctype": base.get("ref_doctype"),
                "doc_id": base.get("doc_id"),
                "url": base.get("url"),
                "recipients": recipients,
            },
            ensure_ascii=False,
        )
        await outbox.put(
            deliver_webhook,
            {"webhook": str(webhook), "event": "notification", "body": body},
            session=session,
        )
    try:
        await delivery_log.record(
            {
                "name": delivery_log.new_id(),
                "notification": rule.get("name"),
                "ref_doctype": base.get("ref_doctype"),
                "doc_id": base.get("doc_id"),
                "recipient": str(webhook or ""),
                "channel": WEBHOOK,
                "status": status,
                "reason": reason,
                "subject": subject,
            },
            session=session,
        )
    except Exception:
        log.exception("notification.delivery_record_failed", channel=WEBHOOK)
    return status == "Queued"


async def _set_after(
    session: AsyncSession, rule: dict[str, Any], doctype: str, doc: dict[str, Any]
) -> None:
    """``set_field`` = ``set_value`` on the document once someone was notified -
    written directly (no save hooks), so it can't set the rule off again."""
    field = (rule.get("set_field") or "").strip()
    if not field or not doc.get("name"):
        return
    try:
        async with system_context(session):
            meta = await doctype_registry.get_meta(doctype)
            fdef = meta.get_field(field) if meta else None
            if fdef is None:
                log.warning("notification.set_field_unknown", rule=rule.get("name"), field=field)
                return
            await db.set_value(doctype, str(doc["name"]), field, rule.get("set_value"))
    except Exception:
        log.exception("notification.set_field_failed", rule=rule.get("name"), field=field)
