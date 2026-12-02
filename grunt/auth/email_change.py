"""Changing a user's email with confirmation (#357, stage 5).

The account is named by its id, so a new address touches nothing but
``User.email``. The change is two steps:

1. :func:`request_email_change` - the user (or a user manager for them) names
   the new address. It is kept in ``User.pending_email`` and a single-use link
   is mailed **to the new address** (only its SHA-256 is stored).
2. :func:`confirm_email_change` - following the link proves the person reads
   that mailbox; only then ``User.email`` changes.

Whatever changes the address (the link, or a user manager on the form),
:func:`on_user_update` (a ``User`` doc event, ``grunt.core_hooks``) tells **the old address**,
and cuts what was mailed there: a password-reset link and pending sign-in
codes stop working.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from grunt.auth.addresses import email_taken, is_valid_email, normalize_email
from grunt.db.api import GruntDB
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import require_session
from grunt.log import log
from grunt.utils.attr_dict import AttrDict
from grunt.utils.templates import render as render_template_text
lazy from grunt.auth.doctypes.User.user import User
lazy from grunt.auth.users import get_user_by_id
lazy from grunt.document.api import documents
lazy from grunt.email.service import PRIORITY_HIGH, email_service
lazy from grunt.i18n import use_language

_db = GruntDB()  # stateless: reads through the context's session

# How long the confirmation link stays valid.
EMAIL_CHANGE_HOURS = 24

# The page the link opens (frontend route, public).
CONFIRM_PATH = "/confirm-email"

_PENDING_FIELDS = ("pending_email", "email_change_token", "email_change_expires_at")


def _expired(expires: datetime | str | None) -> bool:
    if not expires:
        return True
    if isinstance(expires, str):
        expires = datetime.fromisoformat(expires)
    return expires.replace(tzinfo=expires.tzinfo or UTC) < datetime.now(UTC)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def request_email_change(user_id: str, new_email: str, base_url: str) -> str:
    """Remember *new_email* as the pending address of *user_id* and mail it the
    confirmation link (``{base_url}/confirm-email?token=…``). A new request
    replaces the previous one. Returns the address as it will be stored.

    The caller decides who may ask (see ``user_api.request_email_change_api``).
    """
    new = normalize_email(new_email)
    if not is_valid_email(new):
        throw(_("Enter a valid email address"), "VALIDATION_ERROR")
    user = await get_user_by_id(user_id)
    if user is None:
        throw(_("User not found"), "NOT_FOUND")
    assert user is not None
    if new == normalize_email(user.email):
        throw(_("This is already the account's email"), "VALIDATION_ERROR")
    if await email_taken(new, except_user=user.name):
        throw(_("This email is already used by another account"), "CONFLICT")

    token = secrets.token_hex(32)
    await _db.set_value(
        "User",
        user.name,
        {
            "pending_email": new,
            "email_change_token": _token_hash(token),
            "email_change_expires_at": datetime.now(UTC) + timedelta(hours=EMAIL_CHANGE_HOURS),
        },
    )
    url = f"{base_url.rstrip('/')}{CONFIRM_PATH}?token={token}"
    queued = await _send(
        user,
        to=new,
        template="email_change_confirm.html",
        context={"new_email": new, "confirm_url": url, "hours": EMAIL_CHANGE_HOURS},
        texts=lambda: (
            _("Confirm your new email"),
            [
                _("Confirm that %(email)s is the new email of your account:") % {"email": new},
                url,
                _("The link is valid for %(hours)s hours.") % {"hours": EMAIL_CHANGE_HOURS},
                _("If you did not request this, just ignore this email."),
            ],
        ),
    )
    if not queued:
        # Failing the request rolls the new token back: the previous link
        # still works, and nobody is told a letter is on its way.
        throw(_("Could not send the confirmation letter. Try again later."), "ERROR")
    log.info("auth.email_change_requested", user=user.name)
    return new


def pending_email(user: User) -> str | None:
    """The address *user* asked to move to, while its link is still valid."""
    if not user.pending_email or _expired(user.email_change_expires_at):
        return None
    return user.pending_email


async def cancel_email_change(user_id: str) -> None:
    """Forget the pending address of *user_id* - its link stops working."""
    await _db.set_value("User", user_id, dict.fromkeys(_PENDING_FIELDS))


async def confirm_email_change(token: str) -> User:
    """Apply the change the link with *token* was mailed for; the user as it is
    now. A wrong, used, replaced or expired link - a validation error."""
    rows = await _db.get_all(
        "User",
        filters={"email_change_token": _token_hash(token or "")},
        fields=["name", "pending_email", "email_change_expires_at", "email_change_token"],
        limit=1,
    )
    row = rows[0] if rows else None
    if (
        row is None
        or not token
        or not hmac.compare_digest(str(row.email_change_token), _token_hash(token))
        or not row.pending_email
    ):
        throw(_("The link is invalid or has already been used"), "VALIDATION_ERROR")
    assert row is not None
    if _expired(row.email_change_expires_at):
        throw(_("The link has expired. Request the change again."), "VALIDATION_ERROR")

    new = normalize_email(str(row.pending_email))
    # Someone may have taken the address while the link was in the mail.
    if await email_taken(new, except_user=str(row.name)):
        throw(_("This email is already used by another account"), "CONFLICT")

    # Through the document pipeline: validation, version history, the cache of
    # the signed-in user and the notice to the old address (``email_changed``).
    await documents.save_doc(
        "User",
        str(row.name),
        {"email": new, **dict.fromkeys(_PENDING_FIELDS)},
        ignore_permissions=True,
    )
    log.info("auth.email_changed", user=row.name)
    user = await get_user_by_id(str(row.name))
    assert user is not None
    return user


async def on_user_update(doc: dict[str, Any], before: dict[str, Any] | None = None) -> None:
    """``User`` after_update: the address changed - see :func:`email_changed`."""
    old = (before or {}).get("email")
    if old and normalize_email(old) != normalize_email(doc.get("email")):
        await email_changed(AttrDict(doc), str(old))


async def email_changed(user: User | AttrDict, old_email: str) -> None:
    """*user*'s address changed from *old_email*: void what was mailed to the
    old address and tell its owner (they may not be the one who changed it)."""
    # A pending request was made for the old address: it goes too.
    await _db.set_value(
        "User",
        user.name,
        {"reset_token": None, "reset_token_expires_at": None, **dict.fromkeys(_PENDING_FIELDS)},
    )
    await _db.delete("EmailLoginToken", {"email": normalize_email(old_email)})
    if not is_valid_email(old_email):
        return
    if not await _send(
        user,
        to=old_email,
        template="email_changed_notice.html",
        context={"old_email": old_email, "new_email": user.email},
        texts=lambda: (
            _("Your account email was changed"),
            [
                _("The email of your account was changed from %(old)s to %(new)s.")
                % {"old": old_email, "new": user.email},
                _("If you did not do this, contact the administrator right away."),
            ],
        ),
    ):
        log.warning("auth.email_changed_notice_failed", user=user.name)


async def _send(
    user: User | AttrDict,
    *,
    to: str,
    template: str,
    context: dict[str, object],
    texts: Callable[[], tuple[str, list[str]]],
) -> bool:
    """Queue a letter to the account owner, in *their* language: *texts* gives
    the subject and the lines of the plain-text part. False - not queued."""
    with use_language(user.language):
        subject, lines = texts()
        html_body = await render_template_text(template, {"full_name": user.full_name, **context})
        plain = "\n\n".join([_("Hello, %(name)s,") % {"name": user.full_name}, *lines])
    queued = await email_service.queue_email(
        session=require_session(),
        to=to,
        subject=subject,
        body=plain,
        html_body=html_body,
        priority=PRIORITY_HIGH,
        ref_doctype="User",
        ref_name=user.name,
    )
    return bool(queued)
