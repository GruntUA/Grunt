"""Auth service - JWT access tokens and refresh/reset token lifecycle.

User CRUD, password hashing, and authentication logic live in the
User DocType controller: ``grunt.core.doctypes.User.User``.
"""

import uuid
from datetime import UTC, datetime, timedelta

import jwt

from grunt.auth.doctypes.UserSession.user_session import end_all_sessions, session_ttl_minutes
from grunt.auth.passwords import hash_password
from grunt.config import settings
from grunt.db.api import GruntDB
from grunt.errors import throw
from grunt.i18n import _
from grunt.site.env import secret_key
lazy from grunt.auth.doctypes.User.user import User
lazy from grunt.auth.login_policy import mark_password_changed
lazy from grunt.document.api import documents

_db = GruntDB()  # stateless: reads through the context's session

# JWT

# Access tokens are short-lived; the device's UserSession (refreshed through
# its refresh token) is what carries the login across the idle timeout.
ACCESS_TOKEN_MAX_MINUTES = 15

# ``typ`` claim of a session access token (see create_access_token).
ACCESS_TOKEN_TYPE = "access"


def decode_access_token(token: str) -> dict | None:
    """The payload of a valid, unexpired *access* token, else ``None``.

    The one place that decides what authenticates a request: a challenge token
    (MFA, MFA enrollment, email sign-in, passkey) is signed with the same key
    and may carry ``sub``/``uid``, so ``typ`` must be checked, not just the
    signature.
    """
    try:
        payload = jwt.decode(token, secret_key(), algorithms=[settings.algorithm])
    except jwt.PyJWTError:
        return None
    if payload.get("typ") != ACCESS_TOKEN_TYPE:
        return None
    return payload


async def access_token_minutes() -> int:
    """Access-token TTL: short, and never longer than the session idle timeout."""
    return min(ACCESS_TOKEN_MAX_MINUTES, await session_ttl_minutes())


def create_access_token(
    user: User,
    expire_minutes: int | None = None,
    *,
    sid: str | None = None,
    impersonator: User | None = None,
) -> str:
    """Create a JWT with user identity claims to avoid DB lookups on every request.

    When ``impersonator`` is given, the token authenticates as *user* but also
    carries ``imp*`` claims naming the System Manager who opened the session -
    so the UI can show a "you are viewing as …" banner and audit knows who acted.
    """
    minutes = expire_minutes if expire_minutes is not None else settings.access_token_expire_minutes
    expire = datetime.now(UTC) + timedelta(minutes=minutes)
    payload = {
        # Marks this as a session access token. Challenge tokens (MFA, MFA
        # enrollment, email sign-in, passkey) share the signing key and carry
        # sub/uid too - without this claim being required, an MFA challenge
        # handed out after the password step would authenticate as the user.
        "typ": ACCESS_TOKEN_TYPE,
        "sub": user.email,
        "uid": user.id,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "theme": user.theme,
        "roles": user.role_names,
        "exp": expire,
    }
    if sid is not None:
        payload["sid"] = sid
    if impersonator is not None:
        payload["imp"] = impersonator.id
        payload["imp_email"] = impersonator.email
        payload["imp_name"] = impersonator.full_name
    return jwt.encode(payload, secret_key(), algorithm=settings.algorithm)


def create_challenge_token(purpose: str, *, ttl_minutes: int = 5, **claims: object) -> str:
    """Sign a short-lived, single-purpose token.

    Used for stateless multi-step ceremonies where the server has to remember
    something between two HTTP calls without a DB row - MFA hand-off, WebAuthn
    challenges, ... . ``purpose`` is checked on the way back in
    :func:`verify_challenge_token`, so a token minted for one flow can't be
    replayed into another.
    """
    payload: dict[str, object] = {
        **claims,
        "purpose": purpose,
        "exp": datetime.now(UTC) + timedelta(minutes=ttl_minutes),
    }
    return jwt.encode(payload, secret_key(), algorithm=settings.algorithm)


def verify_challenge_token(token: str, purpose: str) -> dict | None:
    """Validate a :func:`create_challenge_token` token; return its claims or None."""
    try:
        payload = jwt.decode(token, secret_key(), algorithms=[settings.algorithm])
    except jwt.PyJWTError:
        return None
    if payload.get("purpose") != purpose:
        return None
    return payload


def create_mfa_token(user: User) -> str:
    """Create a short-lived token meant ONLY for MFA verification during login."""
    return create_challenge_token(
        "mfa", ttl_minutes=5, sub=user.email, uid=user.id, mfa_pending=True
    )


def verify_mfa_token(token: str) -> dict | None:
    """Validate MFA token and return payload if valid."""
    payload = verify_challenge_token(token, "mfa")
    if not payload or not payload.get("mfa_pending"):
        return None
    return payload


def create_mfa_setup_token(user: User) -> str:
    """Token that lets a user whose role requires MFA enroll it during login.

    A separate purpose from :func:`create_mfa_token`, so an MFA *verification*
    token can never be replayed into enrollment (or vice versa). Longer TTL -
    the user may still have to install an authenticator app.
    """
    return create_challenge_token("mfa_setup", ttl_minutes=15, sub=user.email, uid=user.id)


def verify_mfa_setup_token(token: str) -> dict | None:
    """Validate an MFA-setup token and return its claims, or None."""
    return verify_challenge_token(token, "mfa_setup")


# Password reset tokens


async def _find_and_invalidate_token(
    token_field: str, expires_field: str, token: str, *, signed_in: str | None = None
) -> dict | None:
    """Find the User row holding *token* in *token_field*, check expiry, clear it.

    Used by ``consume_password_reset_token``: "look up a user by an opaque
    single-use token, reject if expired, invalidate it".

    Returns the matched row (with at least ``"name"``), or None if the token
    doesn't exist or has expired. With *signed_in* (the user of the request)
    a token of another account is refused - and kept, so the link still works
    after signing out.
    """

    now = datetime.now(UTC)

    users = await documents.get_list(
        "User",
        filters={token_field: token},
        fields=["name", expires_field],
        limit=1,
        ignore_permissions=True,
    )
    if not users:
        return None

    user_data = users[0]
    expires_at = user_data.get(expires_field)
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)

    if not expires_at or expires_at.replace(tzinfo=UTC) < now:
        return None
    if signed_in is not None and user_data["name"] != signed_in:
        throw(
            _("This link is for another account. Sign out first, then open it again."),
            "PERMISSION_DENIED",
        )

    await _db.set_value("User", user_data["name"], token_field, None)
    await _db.set_value("User", user_data["name"], expires_field, None)

    return user_data


async def create_password_reset_token(user_id: str) -> str:
    """Create a 1-hour password reset token. Invalidates prior unused tokens."""

    token = uuid.uuid4().hex + uuid.uuid4().hex  # 64-char hex
    expires_at = datetime.now(UTC) + timedelta(hours=1)

    await _db.set_value("User", user_id, "reset_token", token)
    await _db.set_value("User", user_id, "reset_token_expires_at", expires_at)

    return token


async def consume_password_reset_token(
    token: str, new_password: str, *, signed_in: str | None = None
) -> bool:
    """Verify token and update the user's password. Returns True on success.

    *signed_in* - the user the request runs as: a link of another account is
    refused while someone is signed in (it would reset that account inside
    their session)."""
    user_data = await _find_and_invalidate_token(
        "reset_token", "reset_token_expires_at", token, signed_in=signed_in
    )
    if user_data is None:
        return False

    await _db.set_value(
        "User",
        user_data["name"],
        "hashed_password",
        await hash_password(new_password),
    )

    await mark_password_changed(user_data["name"])
    # A password reset may be a response to a stolen account - sign out everywhere.

    await end_all_sessions(user_data["name"])
    return True
