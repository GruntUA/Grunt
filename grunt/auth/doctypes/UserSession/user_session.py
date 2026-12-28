"""UserSession - one row per signed-in device, holding that device's refresh token.

The row name is the session id (``sid``) carried in every access token, so a
token can be traced back to its device. The refresh token itself is stored
only as a SHA-256 hash and is rotated on every refresh.

A device is a browser profile: the SPA keeps a random id in the
``grunt_device`` cookie. Signing in again from the same browser reuses its row
(new refresh token, same ``sid``) and appends to ``logins``, the last
``SystemSettings.session_login_history`` sign-ins. Without the cookie every
sign-in opens a row of its own.

A session ends when it is revoked (logout, "sign out other devices", password
reset) or after ``SystemSettings.session_timeout`` minutes without a refresh -
an idle timeout, not an absolute one: an active client keeps refreshing its
short-lived access token and each refresh moves ``last_active_at`` forward.
"""

import hashlib
import ipaddress
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.auth.doctypes.UserSessionLogin.user_session_login import UserSessionLogin
from grunt.auth.ip_policy import CLOUDFLARE_RANGES, ip_allowed
from grunt.config import settings
from grunt.db.api import db
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
lazy from grunt.document.api import documents

DEVICE_COOKIE = "grunt_device"

# Networks no visitor from the internet can call from.
_PRIVATE_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")


async def session_ttl_minutes() -> int:
    """Idle timeout of a UserSession, from ``SystemSettings.session_timeout``."""

    minutes = await db.get_single_value(
        "SystemSettings", "session_timeout", settings.access_token_expire_minutes
    )
    try:
        return max(1, int(minutes))
    except TypeError, ValueError:
        return settings.access_token_expire_minutes


_DEVICE_ID = re.compile(r"[0-9a-f]{32}")
DEFAULT_LOGIN_HISTORY = 20
#: How long the refresh token a rotation replaced still refreshes (see rotate_session).
ROTATION_GRACE_SECONDS = 30


class UserSession(Document):
    """DocType controller for UserSession."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    user: str  # User
    refresh_token_hash: str | None = None  # Refresh token hash
    previous_token_hash: str | None = None  # Previous token hash
    rotated_at: datetime | None = None  # Token rotated at
    device_id: str | None = None  # Device ID
    ip_address: str | None = None  # IP address
    user_agent: str | None = None  # Browser / client
    last_active_at: datetime | None = None  # Last activity
    is_active: bool | None = None  # Active
    logins: list[UserSessionLogin] = []  # Sign-ins

    # end: auto-generated types


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _as_utc(value: Any) -> datetime | None:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _forwarded_client(headers: Headers) -> str | None:
    """The client's address by the headers of a trusted proxy.

    A proxy appends the address it was called from (``X-Forwarded-For``) or
    sets it (``X-Real-IP``), but hands on whatever else the client sent, a
    ``CF-Connecting-IP`` of its own making included. So the hops are read from
    the near end, past our proxies, Cloudflare's edges and private networks (a
    tunnel on another host): the first public address is the client. Only
    with none left does ``CF-Connecting-IP`` name it.
    """
    hops = [h.strip() for h in (headers.get("x-forwarded-for") or "").split(",")]
    hops.append((headers.get("x-real-ip") or "").strip())
    hops = [h for h in hops if _is_ip(h)]
    passed = {*settings.trusted_proxies, *_PRIVATE_NETWORKS}
    if settings.trust_cloudflare:
        passed |= CLOUDFLARE_RANGES
    for hop in reversed(hops):
        if not ip_allowed(hop, passed):
            return hop
    cf_ip = (headers.get("cf-connecting-ip") or "").strip()
    if _is_ip(cf_ip):
        return cf_ip
    return hops[0] if hops else None


def client_ip(request: HTTPConnection | None) -> str | None:
    """The caller's real IP behind Cloudflare / a reverse proxy.

    Forwarded-IP headers are honoured only when the connection itself comes
    from ``settings.trusted_proxies`` (any of them) or, with
    ``settings.trust_cloudflare``, from a Cloudflare edge (CF-Connecting-IP
    only); otherwise they could be forged. What such a proxy passes on is
    read by :func:`_forwarded_client`.
    """
    if request is None:
        return None
    peer = request.client.host if request.client else None
    headers = request.headers
    if peer and not ip_allowed(peer, set(settings.trusted_proxies)):
        cf_ip = (headers.get("cf-connecting-ip") or "").strip()
        if cf_ip and settings.trust_cloudflare and ip_allowed(peer, set(CLOUDFLARE_RANGES)):
            return cf_ip
        return peer
    return _forwarded_client(headers) or peer or None


def client_user_agent(request: Request | None) -> str | None:
    return request.headers.get("user-agent") if request is not None else None


def client_device_id(request: HTTPConnection | None) -> str | None:
    """The browser's ``grunt_device`` cookie, if it looks like one."""
    value = request.cookies.get(DEVICE_COOKIE) if request is not None else None
    return value if value and _DEVICE_ID.fullmatch(value) else None


async def deactivate_expired(user_id: str | None, ttl_minutes: int) -> int:
    """Close sessions (of one user, or everyone's) that went idle past the timeout."""
    cutoff = datetime.now(UTC) - timedelta(minutes=ttl_minutes)
    filters: dict[str, Any] = {"is_active": True}
    if user_id is not None:
        filters["user"] = user_id
    rows = await db.get_all(
        "UserSession", filters=filters, fields=["name", "last_active_at"], limit=None
    )
    closed = 0
    for row in rows:
        last = _as_utc(row.last_active_at)
        if last is None or last < cutoff:
            await db.set_value("UserSession", row.name, "is_active", False)
            closed += 1
    return closed


async def open_session(
    user_id: str,
    ip_address: str | None,
    user_agent: str | None,
    *,
    device_id: str | None = None,
    method: str | None = None,
) -> tuple[str, str]:
    """Start a session for a successful login. Returns ``(sid, refresh_token)``.

    A known ``device_id`` of this user takes over that device's row instead
    of opening a new one; the old refresh token stops working.
    """
    refresh_token = secrets.token_hex(32)
    now = datetime.now(UTC)
    user_agent = (user_agent or "")[:512]
    values: dict[str, Any] = {
        "refresh_token_hash": _hash(refresh_token),
        "previous_token_hash": "",
        "rotated_at": None,
        "ip_address": ip_address or "",
        "user_agent": user_agent,
        "last_active_at": now,
        "is_active": True,
    }
    login = {
        "login_at": now,
        "ip_address": ip_address or "",
        "user_agent": user_agent,
        "method": method or "",
    }

    await deactivate_expired(user_id, await session_ttl_minutes())
    rows = []
    if device_id:
        rows = await db.get_all(
            "UserSession",
            filters={"user": user_id, "device_id": device_id},
            fields=["name"],
            order_by="last_active_at",
            order="desc",
            limit=1,
        )
    if not rows:
        sid = uuid.uuid4().hex
        await documents.new_doc(
            "UserSession",
            {
                "name": sid,
                "user": user_id,
                "device_id": device_id or "",
                **values,
                "logins": [login],
            },
            ignore_permissions=True,
        )
        return sid, refresh_token

    sid = rows[0].name
    keep = await db.get_single_value(
        "SystemSettings", "session_login_history", DEFAULT_LOGIN_HISTORY
    )
    doc = await UserSession.get_doc(sid, ignore_permissions=True)
    logins = [{key: row.get(key) for key in login} for row in doc.logins or []]
    logins = [*logins, login][-max(int(keep or 1), 1) :]
    await documents.save_doc(
        "UserSession", sid, {**values, "logins": logins}, ignore_permissions=True
    )
    return sid, refresh_token


async def rotate_session(
    refresh_token: str,
    ip_address: str | None,
) -> tuple[str, str | None, str] | None:
    """Swap a refresh token for a new one. Returns ``(sid, refresh_token, user_id)``.

    The token rotated away last stays good for :data:`ROTATION_GRACE_SECONDS`:
    two clients of one browser (tabs, the Desk and an app's own frontend) share
    the session cookie and may refresh at once. The late one gets ``None`` for
    the token - a new access token, but no new cookie, so the browser keeps the
    token the first refresh set.

    None when the token is unknown, revoked, or its session went idle past
    ``session_timeout``. An idle session isn't closed here - the caller turns
    None into an error, which rolls the request back; ``deactivate_expired``
    closes it on the next login or session listing.
    """
    token_hash = _hash(refresh_token)
    fields = ["name", "user", "last_active_at", "refresh_token_hash", "rotated_at"]
    now = datetime.now(UTC)
    rows = await db.get_all(
        "UserSession",
        filters={"refresh_token_hash": token_hash, "is_active": True},
        fields=fields,
        limit=1,
    ) or await db.get_all(
        "UserSession",
        filters={"previous_token_hash": token_hash, "is_active": True},
        fields=fields,
        limit=1,
    )
    if not rows:
        return None
    row = rows[0]

    last = _as_utc(row.last_active_at)
    if last is None or last + timedelta(minutes=await session_ttl_minutes()) < now:
        return None

    values: dict[str, Any] = {"last_active_at": now}
    if ip_address:
        values["ip_address"] = ip_address
    new_token: str | None = None
    if row.refresh_token_hash == token_hash:
        new_token = secrets.token_hex(32)
        values.update(
            refresh_token_hash=_hash(new_token),
            previous_token_hash=token_hash,
            rotated_at=now,
        )
    else:
        rotated = _as_utc(row.rotated_at)
        if rotated is None or rotated + timedelta(seconds=ROTATION_GRACE_SECONDS) < now:
            return None
    await db.set_value("UserSession", row.name, values)
    return row.name, new_token, row.user


async def session_user(refresh_token: str) -> str | None:
    """The user of the active, not idle session holding *refresh_token* - read
    only, the token is not rotated."""

    rows = await db.get_all(
        "UserSession",
        filters={"refresh_token_hash": _hash(refresh_token), "is_active": True},
        fields=["user", "last_active_at"],
        limit=1,
    )
    if not rows:
        return None
    last = _as_utc(rows[0].last_active_at)
    if last is None or last + timedelta(minutes=await session_ttl_minutes()) < datetime.now(UTC):
        return None
    return rows[0].user


async def end_session(sid: str) -> None:
    """Revoke one session (its refresh token stops working)."""

    await db.set_value("UserSession", sid, "is_active", False)


async def end_session_by_token(refresh_token: str) -> None:
    """Revoke the session holding *refresh_token* (sign-out by the session cookie)."""

    rows = await db.get_all(
        "UserSession",
        filters={"refresh_token_hash": _hash(refresh_token), "is_active": True},
        pluck="name",
        limit=1,
    )
    for sid in rows:
        await db.set_value("UserSession", sid, "is_active", False)


async def end_all_sessions(user_id: str, keep_sid: str | None = None) -> int:
    """Revoke every active session of a user, optionally sparing ``keep_sid``."""

    rows = await db.get_all(
        "UserSession",
        filters={"user": user_id, "is_active": True},
        fields=["name"],
        limit=None,
    )
    ended = [row.name for row in rows if row.name != keep_sid]
    for sid in ended:
        await db.set_value("UserSession", sid, "is_active", False)
    return len(ended)


@whitelist(method="GET", portal=True)
async def list_my_sessions() -> list[dict[str, Any]]:
    """Active sessions of the current user; ``current`` marks this device."""
    current = acting_user()
    assert current.id is not None
    await deactivate_expired(current.id, await session_ttl_minutes())
    rows = await db.get_all(
        "UserSession",
        filters={"user": current.id, "is_active": True},
        fields=["name", "ip_address", "user_agent", "last_active_at", "created_at"],
        order_by="last_active_at",
        order="desc",
        limit=None,
    )
    sid = current.data.get("_sid")
    return [{**row, "current": row.name == sid} for row in rows]


@whitelist(method="DELETE", portal=True)
async def revoke_my_session(session_id: str) -> bool:
    """Sign out one of the current user's devices."""

    current = acting_user()
    owner = await db.get_value("UserSession", session_id, "user")
    if owner is None or owner != current.id:
        throw(_("Session not found"), "NOT_FOUND")
    await end_session(session_id)
    return True


@whitelist(method="POST", portal=True)
async def revoke_other_sessions() -> int:
    """Sign out every device of the current user except this one."""
    current = acting_user()
    assert current.id is not None
    return await end_all_sessions(current.id, keep_sid=current.data.get("_sid"))
