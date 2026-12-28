"""'Sign in with email' provider - passwordless login by a one-time code or a
magic link mailed to the address the user types in.

One ``begin`` call, two ways to finish:

* **code** - ``begin`` hands the browser a ``challenge_token`` and mails a
  6-digit code. ``complete`` needs *both*: the token proves this browser started
  the flow, the code proves the person controls the inbox.
* **magic link** - the same mail carries
  ``{base_url}/login#email_login_token=…``. ``Login.vue`` lifts the fragment and
  posts the self-contained ``token`` to ``complete``.

Both JWTs point at one ``EmailLoginToken`` row (``tid`` claim). Signing in by
*either* path marks that row ``consumed_at`` - so the other path (and any replay)
immediately stops working. A fresh ``begin`` for the same address drops the
previous row. The row also holds the code's keyed HMAC, so nothing brute-forceable
ever leaves the server.
"""

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from grunt.auth.doctypes.User.user import User
from grunt.auth.login import find_or_create_external_user, login_failed
from grunt.auth.providers.base import AuthFlowContext, AuthProvider
from grunt.auth.service import create_challenge_token, verify_challenge_token
from grunt.auth.users import (
    _apply_signup_approval,
    _guard_registration,
    get_user_by_email,
    is_account_locked,
    register_failed_attempt,
    registration_open,
)
from grunt.captcha.service import require_captcha
from grunt.config import settings
from grunt.db.api import db
from grunt.email.service import PRIORITY_HIGH, email_service
from grunt.errors import throw, too_many_requests
from grunt.i18n import _
from grunt.local import require_session
from grunt.log import log
from grunt.middleware.rate_limit import FixedWindowCounter
from grunt.site.env import secret_key
from grunt.utils.templates import render as render_template_text
lazy from grunt.document.api import documents

_CODE_PURPOSE = "email-login-code"
_LINK_PURPOSE = "email-login-link"
_TTL_MINUTES = 15
# Codes one address may be sent while the first of them is still valid.
_CODES_PER_ADDRESS = 5
_code_requests = FixedWindowCounter(_TTL_MINUTES * 60)
_TOKEN_DT = "EmailLoginToken"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _norm_email(raw: str | None) -> str:
    email = (raw or "").strip().lower()
    if not _EMAIL_RE.match(email):
        throw(_("Enter a valid email address"), "VALIDATION_ERROR")
    return email


def _hash_code(email: str, code: str) -> str:
    """Keyed digest of the code - stored server-side, never sent to the client."""
    msg = f"{email}:{code}".encode()
    return hmac.new(secret_key().encode(), msg, hashlib.sha256).hexdigest()


class EmailLoginProvider(AuthProvider):
    name = "email"
    label = "Email"
    kind: ClassVar = "challenge"
    icon = "mail"
    requires_identifier = True

    # sign in

    async def begin(self, ctx: AuthFlowContext) -> dict[str, Any]:
        email = _norm_email(ctx.text("email"))
        # Before the limit: a bot must not use up someone's codes.
        await require_captcha("email_code", ctx.request)
        await self._limit_requests(email)
        await self._require_mail_account()
        code = f"{secrets.randbelow(1_000_000):06d}"

        tid = await self._new_token(email, _hash_code(email, code), ctx.ip_address)
        challenge_token = create_challenge_token(
            _CODE_PURPOSE, ttl_minutes=_TTL_MINUTES, email=email, tid=tid
        )
        link_token = create_challenge_token(
            _LINK_PURPOSE, ttl_minutes=_TTL_MINUTES, email=email, tid=tid
        )
        login_url = f"{ctx.base_url()}/login#email_login_token={link_token}"
        # No account and no way to get one: nothing to sign in to, so no mail to
        # someone who never asked. The answer is the same - it must not tell
        # which addresses have an account.
        if await get_user_by_email(email) is not None or await registration_open():
            await self._send_mail(email, code, login_url)
        else:
            log.info("auth.email_login.unknown_address", ip=ctx.ip_address)
        return {"challenge_token": challenge_token, "ttl_minutes": _TTL_MINUTES}

    async def complete(self, ctx: AuthFlowContext) -> User:
        # magic link - the token came from the inbox, that's the proof
        magic = ctx.text("token")
        if magic:
            claims = verify_challenge_token(magic, _LINK_PURPOSE)
            if not claims:
                throw(_("The link is invalid or expired"), "UNAUTHORIZED")
            assert claims  # throw() above is NoReturn
            await self._consume(
                str(claims.get("tid") or ""),
                _("The link is invalid or already used. Request a new code."),
            )
            return await self._resolve_user(str(claims["email"]))

        # one-time code - needs the browser's token *and* the mailed code
        challenge_token = ctx.text("challenge_token")
        code = ctx.text("code").strip()
        if not challenge_token or not code:
            throw(_("Enter the verification code"), "VALIDATION_ERROR")

        claims = verify_challenge_token(challenge_token, _CODE_PURPOSE)
        if not claims:
            throw(_("The code has expired. Request a new one."), "UNAUTHORIZED")
        assert claims
        email = str(claims["email"])
        tid = str(claims.get("tid") or "")

        row = await self._load_active(tid)
        if row is None:
            throw(_("The code is invalid or already used. Request a new one."), "UNAUTHORIZED")
        assert row

        user = await get_user_by_email(email)
        if user is not None:
            if not user.is_active:
                throw(_("The account is deactivated"), "UNAUTHORIZED")
            if await is_account_locked(user):
                login_failed("locked", ctx.ip_address, user.email)
                throw(_("Too many failed attempts. Try again later."), "RATE_LIMITED")

        if not hmac.compare_digest(str(row.get("code_hash") or ""), _hash_code(email, code)):
            if user is not None:
                await register_failed_attempt(user)
            login_failed("code", ctx.ip_address, user.email if user else None)
            # A wrong guess does NOT burn the token - the user can retry.
            throw(_("Invalid verification code"), "UNAUTHORIZED")

        await self._mark_consumed(tid)
        if user is not None:
            # Counter cleared by issue_login when the login completes.
            return user
        # New address - provision only now that the code has checked out.
        return await self._resolve_user(email)

    # EmailLoginToken row lifecycle

    async def _new_token(self, email: str, code_hash: str, ip: str | None) -> str:
        now = datetime.now(UTC)
        # One live token per address, and opportunistically sweep expired rows.
        await db.delete(_TOKEN_DT, {"email": email})
        await db.delete(_TOKEN_DT, {"expires_at__lt": now})
        doc = await documents.new_doc(
            _TOKEN_DT,
            {
                "email": email,
                "code_hash": code_hash,
                "expires_at": now + timedelta(minutes=_TTL_MINUTES),
                "ip_address": ip or None,
            },
            ignore_permissions=True,
        )
        return doc.name

    async def _load_active(self, tid: str) -> dict | None:
        """The row for *tid* if it exists, is unconsumed and unexpired."""
        if not tid:
            return None

        rows = await documents.get_list(
            _TOKEN_DT,
            filters={"name": tid},
            fields=["name", "code_hash", "expires_at", "consumed_at"],
            limit=1,
            ignore_permissions=True,
        )
        if not rows:
            return None
        row = rows[0]
        if row.get("consumed_at"):
            return None
        exp = row.get("expires_at")
        if isinstance(exp, str):
            exp = datetime.fromisoformat(exp)
        if exp and exp.replace(tzinfo=UTC) < datetime.now(UTC):
            return None
        return row

    async def _mark_consumed(self, tid: str) -> None:
        await db.set_value(_TOKEN_DT, tid, {"consumed_at": datetime.now(UTC)})

    async def _consume(self, tid: str, error: str) -> None:
        """Load-and-burn in one step (magic-link path, no extra factor)."""
        if await self._load_active(tid) is None:
            throw(error, "UNAUTHORIZED")
        await self._mark_consumed(tid)

    # helpers

    async def _limit_requests(self, email: str) -> None:
        """Codes per address, whoever asks: the per-IP limit alone lets many
        addresses fill one inbox."""
        if not settings.rate_limit_enabled:
            return
        allowed, _left, reset_in = await _code_requests.check(
            f"email-code:{email}", _CODES_PER_ADDRESS
        )
        if not allowed:
            raise too_many_requests(headers={"Retry-After": str(reset_in)})

    async def _require_mail_account(self) -> None:
        if await email_service.resolve_outgoing_account_id(require_session()) is None:
            throw(
                _("Email sign-in is unavailable: no mail server is configured"),
                "VALIDATION_ERROR",
            )

    async def _resolve_user(self, email: str) -> User:
        """Existing active user, or a freshly provisioned passwordless one."""
        user = await get_user_by_email(email)
        if user is not None:
            if not user.is_active:
                throw(_("The account is deactivated"), "UNAUTHORIZED")
            return user

        await _guard_registration()
        user = await find_or_create_external_user(email, email.split("@")[0])
        await _apply_signup_approval(user)
        return user

    async def _send_mail(self, email: str, code: str, login_url: str) -> None:

        # Rendered in the request language - the person asking is the recipient.
        plain = "\n\n".join(
            [
                _("Your sign-in code: %(code)s") % {"code": code},
                _("The code and link are valid for %(minutes)s minutes.")
                % {"minutes": _TTL_MINUTES},
                _("Or sign in right away via this link:") + "\n" + login_url,
                _("If you did not try to sign in, just ignore this email."),
            ]
        )
        try:
            html_body: str | None = await render_template_text(
                "email_login.html",
                {"code": code, "login_url": login_url, "ttl_minutes": _TTL_MINUTES},
            )
        except Exception:
            log.warning("auth.email_login.template_failed")
            html_body = None

        session = require_session()
        queued = await email_service.queue_email(
            session=session,
            to=email,
            subject=_("Sign-in code"),
            body=plain,
            html_body=html_body,
            priority=PRIORITY_HIGH,
        )
        await session.flush()
        if not queued:
            log.warning("auth.email_login.queue_failed", email=email)
        else:
            log.info("auth.email_login.sent", email=email)
