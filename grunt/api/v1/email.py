"""Email management whitelisted methods; letters on a document.

RPC: grunt.api.v1.email.compose_context
RPC: grunt.api.v1.email.render_email_template
RPC: grunt.api.v1.email.send_email
"""

import html as html_lib
import re
from datetime import UTC, datetime
from typing import Any

from grunt.api.context import whitelist
from grunt.api.results import Outcome
from grunt.db.api import GruntDB
from grunt.email.compose import account_for, reply_subject, send_on_document, thread_headers
from grunt.email.diagnostics import check_account
from grunt.email.service import (
    SMTP_PASSWORD_MASK,
    EmailService,
    split_addresses,
    uses_oauth,
)
from grunt.email.templates import EmailTemplateError
from grunt.email.templates import render as render_template
from grunt.errors import forbidden, not_found, unprocessable
from grunt.i18n import _
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.notification.rules import MAX_ATTACH_BYTES
from grunt.permissions.guards import doc_guard
from grunt.permissions.rbac import permission_checker
from grunt.utils.sanitize import sanitize_html
from grunt.validators.email import EmailValidator
lazy from grunt.document.api import documents
lazy from grunt.print.pdf import html_to_pdf
lazy from grunt.print.renderer import render_print_html
lazy from grunt.storage.files import read as read_file

EMAIL_RE = re.compile(EmailValidator.pattern)

_db = GruntDB()  # stateless: reads through the context's session


def _mask_password(account: dict[str, Any]) -> dict[str, Any]:
    if account.get("smtp_password"):
        account["smtp_password"] = SMTP_PASSWORD_MASK
    return account


# The form fields check_email_account uses - nothing else of the form is read.
_CHECKED_FIELDS = (
    "email_address", "smtp_server", "smtp_port", "use_tls", "smtp_user", "smtp_password",
    "enable_outgoing", "enable_incoming", "imap_server", "imap_port", "use_ssl", "imap_folders",
)  # fmt: skip


@whitelist(method="POST", perm="grunt.manage_email")
async def check_email_account(
    values: dict[str, Any], account_id: str | None = None
) -> list[dict[str, Any]]:
    """Sign in to the account's SMTP and IMAP servers with the form's *values*
    (saved or not) and report each step with the server's replies - nothing is
    sent or read (:func:`grunt.email.diagnostics.check_account`).

    With *account_id* and no fresh password typed, the stored password is used
    (reads mask it, so the form can't send it back), as is a stored OAuth sign-in.
    """
    account = {k: values.get(k) for k in _CHECKED_FIELDS}
    if account_id:
        stored = await _db.get_value(
            "EmailAccount",
            account_id,
            ["name", "auth_method", "oauth_account", "smtp_password"],
            as_dict=True,
        )
        if stored is None:
            raise not_found(_("Email account not found"))
        password = account.get("smtp_password")
        if not password or password == SMTP_PASSWORD_MASK:
            account["smtp_password"] = stored.smtp_password
        account.update(
            name=stored.name, auth_method=stored.auth_method, oauth_account=stored.oauth_account
        )
    return await check_account(account)


@whitelist(method="POST", perm="grunt.manage_email")
async def send_test_email(account_id: str, recipient: str) -> Outcome:
    """Send a short test message through a saved EmailAccount.

    Uses the stored SMTP settings (the caller is System Manager, so the
    ``after_read`` mask does not apply and the real password is available).
    """
    recipient = (recipient or "").strip()
    if not recipient:
        return {"success": False, "error": _("No recipient address specified.")}

    account = dict(await documents.get_doc("EmailAccount", account_id))
    if not account.get("enable_outgoing"):
        return {"success": False, "error": _("Outgoing email is disabled for this account.")}

    # Reads mask the password - pull the real one straight from the column.
    account["smtp_password"] = await _db.get_value("EmailAccount", account_id, "smtp_password")
    if not account["smtp_password"] and not uses_oauth(account):
        return {
            "success": False,
            "error": _("The SMTP password is not saved. Save the account with a password."),
        }

    try:
        await EmailService.send_now(
            account,
            {
                "subject": _("Grunt test email"),
                "recipient": recipient,
                "content": (
                    _("This is a test email sent from Grunt.")
                    + "\n\n"
                    + _("If you received it, sending email through this account works.")
                ),
            },
        )
        return {"success": True}
    except Exception as e:
        log.warning("email.test_send_failed", account=account_id, error=str(e))
        return {"success": False, "error": str(e)}


@whitelist(method="GET", perm="grunt.manage_email")
async def list_accounts() -> list[dict[str, Any]]:
    result = await documents.get_list("EmailAccount", limit=1000, order_by="created_at")
    return [_mask_password(dict(acc)) for acc in result]


@whitelist(method="GET", perm="grunt.manage_email")
async def get_account(account_id: str) -> dict[str, Any]:
    data = await documents.get_doc("EmailAccount", account_id)
    return _mask_password(dict(data))


@whitelist(method="GET", perm="grunt.manage_email")
async def list_queue(
    status: str | None = None,
    page: int = 1,
    per_page: int = 25,
) -> dict[str, Any]:
    page = int(page)
    per_page = int(per_page)
    filters = {"status": status} if status else None
    records = await documents.get_list(
        "EmailQueue",
        limit=per_page,
        page=page,
        order_by="created_at",
        order="desc",
        filters=filters,
    )
    total = await documents.count("EmailQueue", filters=filters)
    return {"items": records, "total": total, "page": page, "per_page": per_page}


@whitelist(method="POST", perm="grunt.manage_email")
async def retry_item(queue_id: str) -> bool:
    await _db.set_value(
        "EmailQueue",
        queue_id,
        {"status": "Pending", "error_message": None, "retry": 0, "send_after": None},
    )
    return True


# Letters on a document (its timeline: "Write an email" / "Reply")


async def _thread_anchor(doctype: str, doc_id: str, reply_to: str | None) -> dict[str, Any] | None:
    """The letter a new one answers: *reply_to* when it is on this document,
    else the document's latest letter (keeps the correspondence one thread)."""
    fields = [
        "name",
        "direction",
        "subject",
        "sender",
        "recipients",
        "cc",
        "email_account",
        "message_id",
        "in_reply_to",
        "message_references",
    ]
    filters: dict[str, Any] = {"ref_doctype": doctype, "ref_name": doc_id}
    if reply_to:
        filters["name"] = reply_to
    rows = await _db.get_all(
        "EmailMessage",
        filters=filters,
        fields=fields,
        order_by="created_at",
        order="desc",
        limit=1,
    )
    if reply_to and not rows:
        raise not_found(_("The letter is not on this document"))
    return dict(rows[0]) if rows else None


async def _outgoing_accounts() -> list[dict[str, Any]]:
    rows = await _db.get_all(
        "EmailAccount",
        filters={"enable_outgoing": True},
        fields=["name", "email_address", "signature"],
        order_by="email_address",
        order="asc",
        limit=None,
    )
    return [dict(r) for r in rows]


@whitelist(method="GET")
async def compose_context(doctype: str, doc_id: str, reply_to: str | None = None) -> dict[str, Any]:
    """What the "Write an email" dialog starts with: the mailboxes, the one to
    send from, the addressee and subject (a reply - to the answered letter's
    correspondent), the signature, the document's files and the templates."""
    doc = await doc_guard(doctype, doc_id, "write")
    meta = await doctype_registry.get_meta(doctype)
    accounts = await _outgoing_accounts()
    anchor = await _thread_anchor(doctype, doc_id, reply_to)
    default = (anchor or {}).get("email_account") or await account_for(doctype, doc_id)
    names = {a["name"] for a in accounts}
    if default not in names:
        default = accounts[0]["name"] if accounts else None

    to, cc, subject = "", "", ""
    if anchor and reply_to:
        if anchor["direction"] == "Incoming":
            to = anchor.get("sender") or ""
        else:
            to, cc = anchor.get("recipients") or "", anchor.get("cc") or ""
        subject = reply_subject(anchor.get("subject"))
    else:
        if meta and meta.sender_field and doc.get(meta.sender_field):
            to = str(doc[meta.sender_field])
        elif anchor and anchor["direction"] == "Incoming":
            to = anchor.get("sender") or ""
        title_field = (meta.subject_field or meta.title_field) if meta else None
        subject = str(doc.get(title_field or "name") or doc_id)
        if anchor:
            subject = reply_subject(anchor.get("subject") or subject)

    files = await _db.get_all(
        "File",
        filters={"attached_to_doctype": doctype, "attached_to_id": doc_id},
        fields=["name", "file_name", "file_size"],
        order_by="created_at",
        order="asc",
        limit=50,
    )
    templates = await _db.get_all(
        "EmailTemplate",
        filters={"is_active": True},
        or_filters={"reference_doctype": doctype, "reference_doctype__is": "not set"},
        fields=["name", "label", "reference_doctype", "is_default"],
        order_by="label",
        order="asc",
        limit=200,
    )
    return {
        "accounts": [{"name": a["name"], "email_address": a["email_address"]} for a in accounts],
        "signatures": {a["name"]: a.get("signature") or "" for a in accounts},
        "account": default,
        "to": to,
        "cc": cc,
        "subject": subject,
        "files": [dict(f) for f in files],
        "templates": [{"name": t["name"], "label": t["label"]} for t in templates],
        "template": _default_template(templates),
        "can_print": await permission_checker.check(meta, "print", doc) if meta else False,
    }


def _default_template(templates: list[Any]) -> str | None:
    """The default template of the dialog: the DocType's own, else a general one."""
    defaults = [t for t in templates if t["is_default"]]
    own = [t for t in defaults if t["reference_doctype"]]
    chosen = (own or defaults or [None])[0]
    return chosen["name"] if chosen else None


@whitelist(method="GET")
async def render_email_template(doctype: str, doc_id: str, template: str) -> dict[str, Any]:
    """An EmailTemplate filled with the document's values (``{field}``) - one
    bound to another DocType is not offered here, so it is not found."""
    await doc_guard(doctype, doc_id, "write")
    bound = await _db.get_value("EmailTemplate", template, "reference_doctype")
    if bound and bound != doctype:
        raise not_found(_("Email template “%(name)s” not found or disabled") % {"name": template})
    doc = await documents.get_doc(doctype, doc_id)
    context = {k: ("" if v is None else v) for k, v in dict(doc).items() if not isinstance(v, list)}
    try:
        subject, body_text, body_html = await render_template(template, context)
    except EmailTemplateError as e:
        raise not_found(str(e)) from e
    body = body_html or "".join(
        f"<p>{html_lib.escape(line)}</p>" for line in body_text.splitlines() if line.strip()
    )
    return {"subject": subject, "body": body}


def _parse_send_after(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise unprocessable(_("Invalid date and time: %(value)s") % {"value": value}) from None
    when = when if when.tzinfo else when.replace(tzinfo=UTC)
    return when if when > datetime.now(UTC) else None


@whitelist(method="POST")
async def send_email(
    doctype: str,
    doc_id: str,
    to: str,
    subject: str,
    content: str,
    cc: str | None = None,
    bcc: str | None = None,
    email_account: str | None = None,
    reply_to: str | None = None,
    attach_print: bool = False,
    files: list[str] | None = None,
    send_after: str | None = None,
) -> dict[str, Any]:
    """Send a letter from the document (on its timeline at once, ``Queued``).

    ``send_after`` - an ISO date-time to send it at (a naive one is UTC, as the
    form's Datetime field sends it); a past one means now.

    Needs write access to the document (and print access for its PDF). The
    files must be the document's own, up to 10 MB in all.
    """
    doc = await doc_guard(doctype, doc_id, "write")
    meta = await doctype_registry.get_meta(doctype)
    when = _parse_send_after(send_after)
    if not split_addresses(to):
        raise unprocessable(_("Whom to send it to?"))
    for value in (to, cc, bcc):
        for addr in split_addresses(value):
            if not EMAIL_RE.match(addr):
                raise unprocessable(_("Invalid address: %(address)s") % {"address": addr})

    session = require_session()
    accounts = {a["name"]: a for a in await _outgoing_accounts()}
    async with system_context(session):
        chosen = email_account or await account_for(doctype, doc_id)
    if not chosen or chosen not in accounts:
        raise unprocessable(_("No mailbox to send from - set up an email account"))
    async with system_context(session):
        account = dict(await documents.get_doc("EmailAccount", chosen))

    attachments: list[dict[str, Any]] = []
    total = 0
    if attach_print:
        if not meta or not await permission_checker.check(meta, "print", doc):
            raise forbidden(_("Not permitted to print this document"))
        full = await documents.get_doc(doctype, doc_id)
        async with system_context(session):
            html = await render_print_html(doctype, dict(full))
        pdf = await html_to_pdf(html)
        total += len(pdf)
        attachments.append(
            {"filename": f"{doc_id}.pdf", "mimetype": "application/pdf", "content": pdf}
        )
    if files:
        async with system_context(session):
            rows = await _db.get_all(
                "File",
                filters={
                    "name__in": list(files),
                    "attached_to_doctype": doctype,
                    "attached_to_id": doc_id,
                },
                fields=["name", "file_name", "content_type", "file_size"],
                limit=len(files),
            )
            if len(rows) != len(set(files)):
                raise unprocessable(_("Only the document's own files can be attached"))
            for row in rows:
                data = await read_file(row.name)
                total += len(data)
                attachments.append(
                    {
                        "filename": row.file_name or row.name,
                        "mimetype": row.content_type or "application/octet-stream",
                        "content": data,
                    }
                )
    if total > MAX_ATTACH_BYTES:
        raise unprocessable(_("The attachments are over 10 MB"))

    anchor = await _thread_anchor(doctype, doc_id, reply_to)
    in_reply_to, references = thread_headers(anchor) if anchor else (None, None)
    message = await send_on_document(
        session,
        account=account,
        doctype=doctype,
        name=doc_id,
        to=to,
        cc=cc or None,
        bcc=bcc or None,
        subject=subject.strip() or _("(no subject)"),
        body_html=sanitize_html(content or ""),
        attachments=attachments,
        in_reply_to=in_reply_to,
        message_references=references,
        send_after=when,
    )
    return {"message": message}
