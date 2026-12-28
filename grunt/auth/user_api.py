"""User HTTP endpoints - registration, sign-in, profile, MFA, password reset.

Method paths: ``grunt.auth.user_api.<name>``.
"""

from dataclasses import asdict
from typing import Any

from fastapi import HTTPException, Request, Response

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.auth.doctypes.UserSession.user_session import (
    client_device_id,
    client_ip,
    client_user_agent,
    end_all_sessions,
    end_session,
    end_session_by_token,
    rotate_session,
)
from grunt.auth.email_change import (
    cancel_email_change,
    confirm_email_change,
    pending_email,
    request_email_change,
)
from grunt.auth.impersonation import start_impersonation
from grunt.auth.ip_policy import sign_in_ip_allowed
from grunt.auth.login import PASSWORD_CHANGE, issue_login, login_failed
from grunt.auth.login_policy import (
    credential_version,
    mark_password_changed,
    password_login_allowed,
)
from grunt.auth.mfa import (
    MfaConfirmed,
    MfaSetup,
    begin_mfa_setup,
    check_mfa_code,
    confirm_mfa_setup,
    mfa_setup_required,
)
from grunt.auth.password_policy import enforce_password_policy
from grunt.auth.passwords import hash_password
from grunt.auth.service import (
    access_token_minutes,
    consume_password_reset_token,
    create_access_token,
    create_password_reset_token,
    verify_challenge_token,
    verify_mfa_setup_token,
    verify_mfa_token,
)
from grunt.auth.session_cookie import (
    clear_session_cookie,
    same_origin,
    session_token,
    set_session_cookie,
)
from grunt.auth.user_display import resolve_users
from grunt.auth.users import (
    _apply_signup_approval,
    _assign_default_role,
    _auth_user_dump,
    _guard_registration,
    authenticate,
    create_user,
    find_user,
    get_user_by_email,
    get_user_by_id,
    is_account_locked,
    list_users,
    register_failed_attempt,
    site_apps,
)
from grunt.captcha import failures as captcha_failures
from grunt.captcha.service import require_captcha
from grunt.db.api import db
from grunt.errors import throw
from grunt.i18n import _, translation_service
from grunt.local import require_session, session_user
from grunt.log import log
from grunt.permissions.perms import has_perm, user_landing, user_perms
from grunt.utils.attr_dict import AttrDict
from grunt.utils.http import public_base_url
from grunt.utils.templates import render as render_template_text
lazy from grunt.auth.doctypes.User.user import SYSTEM_USER, User, UserPublic
lazy from grunt.auth.mfa import disable_mfa as _disable_mfa
lazy from grunt.document.api import documents
lazy from grunt.email.service import PRIORITY_HIGH, email_service
lazy from grunt.i18n import use_language


@whitelist(method="POST", allow_guest=True)
async def register(
    email: str,
    password: str,
    first_name: str | None = None,
    last_name: str | None = None,
    middle_name: str | None = None,
    request: Request | None = None,
) -> dict[str, Any]:
    """Register a new user."""
    await require_captcha("registration", request)
    await _guard_registration()
    await enforce_password_policy(password)

    existing = await get_user_by_email(email)
    if existing is not None:
        throw(_("User with email '%(email)s' already exists") % {"email": email}, "CONFLICT")

    user = await create_user(email, password, first_name or "", last_name or "", middle_name)
    await _assign_default_role(user.id)
    pending = await _apply_signup_approval(user)
    return {**UserPublic.dump(user), "approval_pending": pending}


@whitelist(method="POST", allow_guest=True)
async def register_full_name_api(
    email: str, password: str, full_name: str, request: Request | None = None
) -> dict[str, Any]:
    """Register a new user using a single full_name string."""
    await require_captcha("registration", request)
    await _guard_registration()
    await enforce_password_policy(password)

    name_parts = full_name.split(maxsplit=1)
    first_name = name_parts[0] if name_parts else ""
    # last_name is required on User: a one-word name (a nickname) fills both.
    last_name = name_parts[1] if len(name_parts) > 1 else first_name
    user = await create_user(email, password, first_name, last_name, None)
    await _assign_default_role(user.id)
    pending = await _apply_signup_approval(user)
    return {**(await _auth_user_dump(user)), "approval_pending": pending}


@whitelist(method="POST", allow_guest=True)
async def login_api(
    email: str, password: str, response: Response, request: Request | None = None
) -> dict[str, Any]:
    """Authenticate a user and issue auth tokens or MFA challenge token."""
    await require_captcha("login", request, identity=email)
    try:
        user = await authenticate(email, password)
    except ValueError as exc:
        if str(exc) == "locked":
            login_failed("locked", client_ip(request), email)  # only an account locks
            await captcha_failures.count(email, client_ip(request))
            throw(_("Account temporarily locked. Try again later."), "TOO_MANY_REQUESTS")
        raise

    if user is None:
        known = await get_user_by_email(email)
        login_failed("credentials", client_ip(request), known.email if known else None)
        await captcha_failures.count(email, client_ip(request))
        throw(_("Incorrect email or password"), "UNAUTHORIZED")
    if not await password_login_allowed(user):
        throw(_("Password sign-in is off on this site - use single sign-on"), "PERMISSION_DENIED")

    return await issue_login(
        user,
        response=response,
        ip_address=client_ip(request),
        user_agent=client_user_agent(request),
        device_id=client_device_id(request),
        method="password",
    )


@whitelist(method="POST", allow_guest=True)
async def change_expired_password_api(
    password_change_token: str,
    new_password: str,
    response: Response,
    request: Request | None = None,
) -> dict[str, Any]:
    """Set a new password after a sign-in found the old one expired
    (``password_change_required``), then go on with that sign-in - MFA next,
    if the user has it. The new password must differ from the old one."""
    payload = verify_challenge_token(password_change_token, PASSWORD_CHANGE)
    if not payload:
        throw(_("The sign-in has expired - sign in again"), "UNAUTHORIZED")
    user = await get_user_by_id(payload["uid"])
    if not user or not user.id or not user.is_active:
        throw(_("User not found"), "UNAUTHORIZED")
    # Issued for this very password: not after it was changed (by anyone, or by
    # this challenge already).
    if payload.get("ver") != credential_version(user):
        throw(_("The sign-in has expired - sign in again"), "UNAUTHORIZED")
    # SSO only may have been switched on since.
    if not await password_login_allowed(user):
        throw(_("Password sign-in is off on this site - use single sign-on"), "PERMISSION_DENIED")
    await enforce_password_policy(new_password)
    if user.hashed_password and await user.check_password(new_password):
        throw(_("Choose a password different from the old one"), "VALIDATION_ERROR")
    await db.set_value("User", user.id, "hashed_password", await hash_password(new_password))
    await mark_password_changed(user.id)
    await end_all_sessions(user.id)
    user = await get_user_by_id(user.id)
    assert user is not None
    return await issue_login(
        user,
        response=response,
        ip_address=client_ip(request),
        user_agent=client_user_agent(request),
        device_id=client_device_id(request),
        method="password_change",
    )


@whitelist(method="POST", allow_guest=True)
async def mfa_login_api(
    mfa_token: str,
    code: str,
    response: Response,
    request: Request | None = None,
) -> dict[str, Any]:
    """Verify MFA challenge token+code and issue full auth tokens."""
    payload = verify_mfa_token(mfa_token)
    if not payload:
        throw(_("Invalid or expired MFA token"), "UNAUTHORIZED")

    user = await get_user_by_id(payload["uid"])
    if not user or not user.is_active:
        throw(_("User not found"), "UNAUTHORIZED")

    # The password step already reset the failure counter, so a wrong second
    # factor must count against the same lockout - a 6-digit code is guessable.
    if await is_account_locked(user):
        login_failed("locked", client_ip(request), user.email)
        throw(_("Account temporarily locked. Try again later."), "TOO_MANY_REQUESTS")
    try:
        await check_mfa_code(user, code)
    except HTTPException:
        await register_failed_attempt(user)
        login_failed("mfa", client_ip(request), user.email)
        raise
    except Exception as exc:
        log.error("auth.mfa_verify_error", error=str(exc))
        raise

    # Counter cleared by issue_login once the full login completes below.
    # honor_mfa=False: the second factor has just been proven here.
    return await issue_login(
        user,
        response=response,
        ip_address=client_ip(request),
        user_agent=client_user_agent(request),
        device_id=client_device_id(request),
        method="password",
        honor_mfa=False,
    )


async def _user_for_mfa_setup(mfa_token: str) -> User:
    """Resolve the user behind an ``mfa_setup`` token who still has to enroll."""
    payload = verify_mfa_setup_token(mfa_token)
    if not payload:
        throw(_("Invalid or expired MFA setup token"), "UNAUTHORIZED")
    user = await get_user_by_id(payload["uid"])
    if not user or not user.is_active or not await mfa_setup_required(user):
        throw(_("MFA setup is unavailable"), "UNAUTHORIZED")
    return user


@whitelist(method="POST", allow_guest=True)
async def mfa_enroll_begin(mfa_token: str) -> MfaSetup:
    """Login-time MFA enrollment, step 1: a fresh TOTP secret + QR code."""
    return await begin_mfa_setup(await _user_for_mfa_setup(mfa_token))


@whitelist(method="POST", allow_guest=True)
async def mfa_enroll_complete(
    mfa_token: str,
    code: str,
    response: Response,
    request: Request | None = None,
) -> dict[str, Any]:
    """Login-time MFA enrollment, step 2: confirm the code, then sign in.

    Returns the regular login payload plus ``backup_codes`` to show once.
    """
    user = await _user_for_mfa_setup(mfa_token)
    backup_codes = await confirm_mfa_setup(user, code)
    user.mfa_enabled = True
    payload = await issue_login(
        user,
        response=response,
        ip_address=client_ip(request),
        user_agent=client_user_agent(request),
        device_id=client_device_id(request),
        method="password",
        honor_mfa=False,
    )
    return {**payload, "backup_codes": backup_codes}


@whitelist(method="GET", portal=True)
async def whoami() -> dict[str, Any]:
    """Return the currently authenticated user.

    Re-reads the row from the DB (the context user is built from JWT claims and
    lacks profile fields like ``mfa_enabled`` / ``language`` / ``timezone``).
    """
    ctx_user = acting_user()
    user = (await get_user_by_id(ctx_user.id) if ctx_user.id else None) or ctx_user
    return {
        **UserPublic.dump(user),
        "mfa_enabled": bool(user.mfa_enabled),
        "has_password": bool(getattr(user, "hashed_password", None)),
        # A new address waiting for its confirmation link (grunt.auth.email_change).
        "pending_email": pending_email(user) if ctx_user.id else None,
        "language": getattr(user, "language", None) or None,
        "timezone": getattr(user, "timezone", None) or None,
        # Set only while a System Manager is viewing the system as this user.
        "impersonated_by": ctx_user.data.get("_impersonator"),
        # What the UI may offer (grunt.permissions.perms); "*" - everything.
        "permissions": sorted(await user_perms(ctx_user.name)),
        # Site-only users don't get the workspace; home_page - where to land.
        **asdict(await user_landing(ctx_user.name)),
        # Installed on this site - the UI hides the other apps' pieces (users.site_apps).
        "apps": site_apps(),
    }


@whitelist(method="POST", portal=True)
async def update_me_api(
    theme: str | None = None,
    language: str | None = None,
    timezone: str | None = None,
) -> dict[str, Any]:
    """Update current user preferences and return updated profile."""
    user = acting_user()

    values: dict[str, Any] = {}
    if theme is not None:
        if theme not in ("light", "dark", "system"):
            throw(_("Invalid theme value"), "VALIDATION_ERROR")
        values["theme"] = theme
    if language is not None:
        # "" clears the preference (follow the site default).
        if language and language not in translation_service.ui_languages():
            throw(_("Invalid language value"), "VALIDATION_ERROR")
        values["language"] = language or None
    if timezone is not None:
        values["timezone"] = timezone.strip()

    assert user.id is not None
    if values:
        await documents.set_value("User", user.id, values)

    updated = await get_user_by_id(user.id)
    if updated is None:
        throw(_("User not found"), "NOT_FOUND")
    return await _auth_user_dump(updated)


@whitelist(method="POST", allow_guest=True)
async def refresh_api(response: Response, request: Request | None = None) -> dict[str, Any]:
    """A new access token for the browser's session (the session cookie), which
    is rotated on the way."""

    refresh_token = session_token(request)
    if not refresh_token or not same_origin(request):
        throw(_("Invalid or expired refresh token"), "UNAUTHORIZED")
    rotated = await rotate_session(refresh_token, client_ip(request))
    if rotated is None:
        throw(_("Invalid or expired refresh token"), "UNAUTHORIZED")

    sid, new_refresh_token, user_id = rotated
    user = await get_user_by_id(user_id)
    if user is None or not user.is_active:
        throw(_("Invalid or expired refresh token"), "UNAUTHORIZED")

    # A role started requiring MFA after this session was opened (or MFA was
    # turned off), or the session moved to an address the user's role does not
    # allow: end the session so the next sign-in goes through the policy.

    if not await sign_in_ip_allowed(user, client_ip(request)):
        await end_session(sid)
        throw(_("Sign-in from this IP address is not allowed for your role"), "UNAUTHORIZED")

    if await mfa_setup_required(user):
        await end_session(sid)
        throw(_("Your role requires two-factor authentication; sign in again"), "UNAUTHORIZED")

    if new_refresh_token:
        await set_session_cookie(response, new_refresh_token)
    return {
        "access_token": create_access_token(user, await access_token_minutes(), sid=sid),
        "mfa_token": None,
        "token_type": "bearer",
        "user": await _auth_user_dump(user),
        "mfa_required": False,
    }


@whitelist(method="POST", allow_guest=True)
async def logout_api(response: Response, request: Request | None = None) -> bool:
    """End this browser's session (other devices stay signed in) and drop its cookie.

    Works with an expired access token too: the session is found by the cookie.
    """
    if (refresh_token := session_token(request)) and same_origin(request):
        await end_session_by_token(refresh_token)
    clear_session_cookie(response)
    return True


@whitelist(method="POST", perm="grunt.impersonate")
async def start_impersonation_api(user_id: str) -> dict[str, Any]:
    """Open a short-lived session as another user. System Manager only.

    Returns an access token (no refresh token) that authenticates as
    ``user_id`` with that user's roles, plus an ``impersonated_by`` block.
    """
    actor = acting_user()
    return await start_impersonation(actor, user_id)


@whitelist(method="POST", portal=True)
async def stop_impersonation_api() -> bool:
    """Log the end of an impersonation session.

    The real session is restored client-side from the tokens it stashed before
    starting; this endpoint only records that the view-as session was closed.
    """
    user = acting_user()
    imp = user.data.get("_impersonator") if hasattr(user, "data") else None
    if imp:
        log.warning(
            "auth.impersonation.stop",
            actor=imp.get("email"),
            target=user.email,
        )
    return True


@whitelist(method="GET")
async def list_colleagues_api() -> list[dict[str, Any]]:
    """The people directory for any signed-in user: active accounts with just
    what a picker shows (sharing, assigning) - no roles, no account state."""
    rows = await db.get_all(
        "User",
        filters={"is_active": True},
        fields=["name", "email", "full_name", "avatar"],
        order_by="full_name",
        limit=10_000,
    )
    return [{"id": r.name, **r} for r in rows if r.name != SYSTEM_USER.name]


@whitelist(method="GET")
async def users_display_api(ids: list[str]) -> dict[str, dict[str, Any]]:
    """``id -> {id, name, email, avatar}`` for user references a page shows
    (``owner``, Link->User...) - the same directory data as
    :func:`list_colleagues_api`, but for any account, inactive ones included,
    since old records still name them."""
    return {k: v.as_dict() for k, v in (await resolve_users(ids[:500])).items()}


@whitelist(method="GET", perm="grunt.manage_users")
async def list_users_detailed_api() -> list[dict[str, Any]]:
    """List all users with fields needed by the admin REST endpoint."""
    users = await list_users()
    return [
        {
            "id": u.id,
            "email": u.email,
            "full_name": u.full_name,
            "roles": u.roles,
            "theme": u.theme,
            "avatar": u.avatar,
            "mfa_enabled": bool(u.mfa_enabled),
            "is_active": bool(u.is_active),
            "signup_state": getattr(u, "signup_state", None) or "approved",
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in users
    ]


@whitelist(method="GET", perm="grunt.manage_users")
async def list_pending_users_api() -> list[AttrDict]:
    """Self-registered users awaiting approval. System Manager only."""
    rows = await documents.get_list(
        "User",
        filters={"signup_state": "pending"},
        fields=["name", "email", "full_name", "created_at"],
        order_by="created_at asc",
        limit=500,
    )
    return rows


async def _set_signup_state(user_id: str, state: str) -> bool:
    user = await find_user(user_id)
    if not user or not user.id:
        throw(_("User not found"), "NOT_FOUND")
    await documents.set_value(
        "User",
        user.id,
        {"signup_state": state, "is_active": state == "approved"},
    )
    log.info("user.signup_state_changed", email=user.email, state=state)
    return True


@whitelist(method="POST", perm="grunt.manage_users")
async def approve_user_api(user_id: str) -> bool:
    """Approve a pending registration - the user can now sign in. System Manager only."""
    return await _set_signup_state(user_id, "approved")


@whitelist(method="POST", perm="grunt.manage_users")
async def reject_user_api(user_id: str) -> bool:
    """Reject a pending registration. System Manager only."""
    return await _set_signup_state(user_id, "rejected")


@whitelist(method="POST", portal=True)
async def set_user_password_api(
    user_id: str, new_password: str, current_password: str | None = None
) -> bool:
    """Set a new password for a user.

    A user may change *their own* password by passing their ``current_password``.
    When the account has no password yet (provisioned via OIDC / email link),
    that check is skipped - it is a first-time set. Changing *someone else's*
    password requires the System Manager role.
    """
    user = await find_user(user_id)
    if not user or not user.id:
        throw(_("User not found"), "NOT_FOUND")

    current = acting_user()
    is_self = bool(
        current
        and ((current.id and current.id == user.id) or (current.name and current.name == user.name))
    )
    is_admin = bool(current) and await has_perm("grunt.manage_users")

    if not is_admin:
        if not is_self:
            throw(_("Not permitted to change another user's password"), "PERMISSION_DENIED")
        # A first-time set (no existing password) needs no current-password proof.
        if user.hashed_password and (
            not current_password or not await user.check_password(current_password)
        ):
            throw(_("The current password is incorrect"), "PERMISSION_DENIED")

    await enforce_password_policy(new_password)
    # Authorised above (self + current password, or an admin): the hash is a
    # field hidden from its owner, so it is written past the field rules.
    await db.set_value("User", user.id, "hashed_password", await hash_password(new_password))
    await mark_password_changed(user.id)
    # The old password may be what someone else signed in with: end the other
    # sessions - all of them when an admin set it, all but this one for the user.
    await end_all_sessions(user.id, keep_sid=current.data.get("_sid") if is_self else None)
    return True


async def _email_change_target(user_id: str | None, current_password: str | None) -> User:
    """The user whose email a request may change: one's own (proving the
    current password, when the account has one - a stolen session must not be
    enough to move the account to another mailbox) or anyone's for a user
    manager."""
    current = acting_user()
    user = await find_user(user_id) if user_id else await get_user_by_id(current.id)
    if not user or not user.id:
        throw(_("User not found"), "NOT_FOUND")
    if await has_perm("grunt.manage_users"):
        return user
    if user.id != current.id:
        throw(_("Not permitted to change another user's email"), "PERMISSION_DENIED")
    if user.hashed_password and (
        not current_password or not await user.check_password(current_password)
    ):
        throw(_("The current password is incorrect"), "PERMISSION_DENIED")
    return user


@whitelist(method="POST", portal=True)
async def request_email_change_api(
    new_email: str,
    user_id: str | None = None,
    current_password: str | None = None,
    request: Request | None = None,
) -> dict[str, Any]:
    """Start changing an email: the link goes to *new_email*, the address
    changes once it is followed. ``user_id`` - someone else's (user managers)."""
    user = await _email_change_target(user_id, current_password)
    pending = await request_email_change(user.id, new_email, public_base_url(request))
    return {"pending_email": pending}


@whitelist(method="POST", portal=True)
async def cancel_email_change_api(user_id: str | None = None) -> bool:
    """Forget a requested email change - its link stops working."""
    current = acting_user()
    user = await find_user(user_id) if user_id else await get_user_by_id(current.id)
    if not user or not user.id:
        throw(_("User not found"), "NOT_FOUND")
    if user.id != current.id and not await has_perm("grunt.manage_users"):
        throw(_("Not permitted to change another user's email"), "PERMISSION_DENIED")
    await cancel_email_change(user.id)
    return True


@whitelist(method="POST", allow_guest=True)
async def confirm_email_change_api(token: str) -> dict[str, Any]:
    """Follow the link from the letter: the account's email becomes the new
    address. Needs no sign-in - the link may be opened on another device."""
    user = await confirm_email_change(token)
    return {"email": user.email}


async def _current_user_doc() -> User:
    """The signed-in user's full row (with MFA columns), for the MFA endpoints."""
    current = acting_user()
    assert current.id is not None
    user = await get_user_by_id(current.id)
    if not user:
        throw(_("User not found"), "NOT_FOUND")
    return user


@whitelist(method="POST", portal=True)
async def setup_mfa() -> MfaSetup:
    """Start MFA setup for the current user."""
    return await begin_mfa_setup(await _current_user_doc())


@whitelist(method="POST", portal=True)
async def confirm_mfa(code: str) -> MfaConfirmed:
    """Confirm MFA setup for the current user."""
    return {"backup_codes": await confirm_mfa_setup(await _current_user_doc(), code)}


@whitelist(method="POST", portal=True)
async def verify_mfa(code: str) -> bool:
    """Verify a TOTP or backup code for the current user."""
    await check_mfa_code(await _current_user_doc(), code)
    return True


@whitelist(method="POST", portal=True)
async def disable_mfa() -> bool:
    """Disable MFA for the current user."""
    await _disable_mfa(await _current_user_doc())
    return True


@whitelist(method="POST", allow_guest=True)
async def forgot_password_api(email: str, request: Request | None = None) -> bool:
    """Queue a password reset email if the user exists (always returns success)."""
    await require_captcha("password_recovery", request)
    user = await get_user_by_email(email)
    if user is None or not user.id:
        return True

    token = await create_password_reset_token(user.id)
    # Build the link from the caller's real origin (Host / X-Forwarded-Proto),
    # not the APP_URL default which is localhost in most deployments.
    reset_url = f"{public_base_url(request)}/reset-password?token={token}"

    try:
        # The mail is for the account owner - render it in *their* language.
        with use_language(user.language):
            html_body = await render_template_text(
                "password_reset.html",
                {"full_name": user.full_name, "reset_url": reset_url},
            )
            plain = "\n\n".join(
                [
                    _("Hello, %(name)s,") % {"name": user.full_name},
                    _("Password reset link (valid for 1 hour):"),
                    reset_url,
                    _("If you did not request this, just ignore this email."),
                ]
            )
            subject = _("Password reset")
        session = require_session()
        await email_service.queue_email(
            session=session,
            to=user.email,
            subject=subject,
            body=plain,
            html_body=html_body,
            priority=PRIORITY_HIGH,
        )
        await session.flush()
        log.info("auth.forgot_password", email=user.email)
    except Exception:
        # Stay silent to the caller (anti-enumeration), but keep the traceback -
        # a swallowed warning here left us blind when a request landed mid-reload.
        log.warning("auth.forgot_password_email_queue_failed", email=user.email, exc_info=True)

    return True


@whitelist(method="POST", allow_guest=True)
async def reset_password_api(token: str, new_password: str) -> bool:
    """Reset password using a valid reset token."""
    await enforce_password_policy(new_password)

    reset_ok = await consume_password_reset_token(token, new_password, signed_in=session_user())
    if not reset_ok:
        throw(_("Invalid or expired reset token"), "VALIDATION_ERROR")
    return True
