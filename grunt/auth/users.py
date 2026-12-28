"""User accounts service - password hashing, lookups, creation, sign-in lockout.

The User DocType controller lives in ``grunt.auth.doctypes.User.user``, the
HTTP endpoints in ``grunt.auth.user_api``, password hashing in
``grunt.auth.passwords``.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from grunt.auth.addresses import normalize_email
from grunt.auth.doctypes.UserRole.user_role import UserRole, get_user_role_rows
from grunt.auth.passwords import hash_password, needs_rehash, verify_password
from grunt.config import settings
from grunt.db.api import db
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import active_role_rows, require_session, system_context
from grunt.log import log
from grunt.permissions.perms import has_perm, user_landing, user_perms
from grunt.site.manager import site_manager
lazy from grunt.auth.doctypes.Role.role import Role
lazy from grunt.auth.doctypes.User.user import User
lazy from grunt.document.api import documents

_MAX_ATTEMPTS = 10
_LOCKOUT_MINUTES = 30

# Columns needed to authorize and identify an already-logged-in user on an
# ordinary request (see grunt.auth.dependencies.current_user/optional_user).
# Deliberately excludes password/token/MFA-secret columns - those only ever
# matter during login, password-reset, or MFA setup, which fetch the user
# themselves via get_user_by_email/get_user_by_id without this restriction.
AUTH_CONTEXT_FIELDS: list[str] = [
    "name",
    "owner",
    "created_at",
    "modified_at",
    "modified_by",
    "first_name",
    "last_name",
    "middle_name",
    "full_name",
    "avatar",
    "email",
    "phone",
    "birth_date",
    "gender",
    "timezone",
    "bio",
    "is_active",
    "signup_state",
    "mfa_enabled",
    "theme",
    "language",
    "last_login",
]


# User CRUD


async def _get_user_by(fields: list[str] | None = None, **filter_kwargs: str) -> User | None:
    """Look up a user by a single field (email or name). Runs as SYSTEM_USER -
    needed pre-login, when no real user is in context yet.

    ``fields`` restricts the SELECT to those columns (see ``AUTH_CONTEXT_FIELDS``);
    omit it to fetch the full row, including password/token/MFA columns.
    """
    session = require_session()
    async with system_context(session):
        found = await User.get_list(filters=filter_kwargs, fields=fields, limit=1)
        if not found:
            return None
        user = found[0]
        await _attach_roles(user)
        return user


async def _attach_roles(user: User) -> None:
    """``roles`` - names held today; ``role_rows`` - every assignment with its
    scope and period, so the roles in force are decided on each request even
    from a cached user (:func:`grunt.local.session_role_rows`)."""
    rows = await get_user_role_rows(user.name) if user.name else []
    user.role_rows = rows
    user.roles = list(dict.fromkeys(r["role_name"] for r in active_role_rows(rows)))


async def get_user_by_email(email: str, *, fields: list[str] | None = None) -> User | None:
    """Look up a user by email, whatever its case. See :func:`_get_user_by`."""
    return await _get_user_by(fields, email=normalize_email(email))


async def get_users_by_ids(user_ids: list[str], *, fields: list[str] | None = None) -> list[User]:
    """Batch lookup by id - one query instead of N :func:`get_user_by_id` calls.

    Unlike :func:`get_user_by_id`, this does not attach ``roles`` (not
    needed by its current callers, e.g. the sidebar's people list).
    """

    if not user_ids:
        return []

    session = require_session()
    async with system_context(session):
        return await User.get_list(
            filters={"name__in": user_ids}, fields=fields, limit=len(user_ids)
        )


async def get_user_by_id(user_id: str, *, fields: list[str] | None = None) -> User | None:
    """Look up a user by id. See :func:`_get_user_by`."""
    return await _get_user_by(fields, name=user_id)


async def find_user(user: str, *, fields: list[str] | None = None) -> User | None:
    """A user as an API names them: their id or, as a person would type it,
    their email (#357)."""
    found = await get_user_by_id(user, fields=fields)
    if found is None and "@" in user:
        found = await get_user_by_email(user, fields=fields)
    return found


async def get_auth_context_user(uid: str) -> User | None:
    """Resolve the authenticated user for request context - email/is_active/roles
    plus display profile fields (``AUTH_CONTEXT_FIELDS``).

    Used by :func:`grunt.auth.dependencies.current_user`/``optional_user`` on
    (almost) every request, so this goes through ``documents.doc_cache`` (a
    generic per-document cache, see ``grunt/cache/document_cache.py``) instead
    of hitting the DB each time. The cache is invalidated on every ``User``
    write (see :mod:`grunt.db.written`), so a role change or
    deactivation still takes effect on the very next request - a cache hit is
    never more than that stale-write race, not a TTL.
    """
    if not settings.doc_cache_enabled:
        return await get_user_by_id(uid, fields=AUTH_CONTEXT_FIELDS)

    cached = await documents.doc_cache.get("User", uid)
    if cached is not None:
        user = User(**cached)
        user.session = require_session()
        return user

    user = await get_user_by_id(uid, fields=AUTH_CONTEXT_FIELDS)
    if user is not None:
        await documents.doc_cache.set("User", uid, dict(user.data))
    return user


async def list_users() -> list[User]:
    """List all users. Runs as SYSTEM_USER - callers (CLI, admin API) gate access
    themselves before calling this."""
    session = require_session()
    engine = site_manager.get_engine(site_manager.get_active_site())
    async with system_context(session, engine):
        users = await User.get_list(limit=10_000)
        for user in users:
            await _attach_roles(user)
        return users


async def create_user(
    email: str,
    password: str,
    first_name: str,
    last_name: str,
    middle_name: str | None,
) -> User:
    """Create a new user. The first user automatically gets the "System Manager" role."""
    session = require_session()
    engine = site_manager.get_engine(site_manager.get_active_site())
    async with system_context(session, engine):
        is_first_user = await documents.count("User") == 0
        created = await User.create(
            email=email,
            first_name=first_name,
            last_name=last_name,
            middle_name=middle_name,
            password=password,
            is_active=True,
        )
        if is_first_user:
            await _grant_system_manager(str(created.name))
        log.info("user.created", email=email, first_user=is_first_user)

    user = await get_user_by_email(email)
    assert user is not None
    return user


async def _grant_system_manager(user_id: str) -> None:
    """Ensure the "System Manager" role exists and assign it to *user_id* -
    used to make the first user on a site an administrator."""
    if not await db.exists("Role", {"role_name": "System Manager"}):
        await Role.create(role_name="System Manager", permissions=["*"])
    await documents.save_doc("User", user_id, {"roles": [{"role_name": "System Manager"}]})


# Sign-in lockout


async def is_account_locked(user: User) -> bool:
    """True while ``user.locked_until`` is still in the future."""
    if not user.locked_until:
        return False
    locked_until = user.locked_until
    if locked_until.tzinfo is not None and locked_until.utcoffset() is not None:
        locked_until = locked_until.astimezone(UTC)
    else:
        locked_until = locked_until.replace(tzinfo=UTC)
    return locked_until > datetime.now(UTC)


async def register_failed_attempt(user: User) -> None:
    """Count one failed sign-in; lock the account past ``max_login_attempts``
    (``SystemSettings``) for ``account_lockout_duration`` minutes.

    Shared by every authentication factor (password, email code, ...).
    """
    max_attempts = int(
        await db.get_single_value("SystemSettings", "max_login_attempts", _MAX_ATTEMPTS)
        or _MAX_ATTEMPTS
    )
    lockout_minutes = int(
        await db.get_single_value("SystemSettings", "account_lockout_duration", _LOCKOUT_MINUTES)
        or _LOCKOUT_MINUTES
    )
    assert user.name
    session = require_session()
    async with system_context(session):
        # Fresh count, not the copy loaded at the start of the request.
        stored = await db.get_value("User", user.name, "login_attempts")
        new_attempts = int(stored or 0) + 1
        updates: dict = {"login_attempts": new_attempts}
        if new_attempts >= max_attempts:
            updates["locked_until"] = datetime.now(UTC) + timedelta(minutes=lockout_minutes)
            updates["login_attempts"] = 0
        await db.set_value("User", user.name, updates)
    # Persist now: the caller rejects the sign-in by raising, and the request
    # session is rolled back on an exception - which would otherwise undo this
    # counter and leave guessing unlimited. Only ever called from an auth
    # *failure* path (login / MFA), which holds no other pending writes to
    # flush - so committing the request session here discards nothing else.
    await session.commit()


async def clear_failed_attempts(user: User) -> None:
    """Reset the failed-sign-in counter and any lock after a success."""

    assert user.name
    await db.set_value("User", user.name, {"login_attempts": 0, "locked_until": None})


async def authenticate(email: str, password: str) -> User | None:
    """Return user if credentials are valid, else None.

    Tracks failed attempts and locks the account after ``max_login_attempts``
    (``SystemSettings``) failures for ``account_lockout_duration`` minutes.
    Raises ``ValueError("locked")`` when the account is temporarily locked.
    """

    user = await get_user_by_email(email)
    if user is None:
        return None

    if await is_account_locked(user):
        raise ValueError("locked")

    valid = bool(user.hashed_password) and await verify_password(password, user.hashed_password)

    if not valid:
        await register_failed_attempt(user)
        return None

    if needs_rehash(user.hashed_password):
        # An older scheme (or written before the site had its pepper): the
        # password is at hand only now - store it in the current one.
        # Only over the hash just verified: a password changed meanwhile
        # must not be put back to the old one.
        hashed = await hash_password(password)
        if await db.bulk_update(
            "User",
            {"name": user.name, "hashed_password": user.hashed_password},
            {"hashed_password": hashed},
        ):
            user.hashed_password = hashed

    # NB: the counter is cleared in issue_login (full-login completion), not
    # here - a password success that still owes an MFA code must not reset the
    # lockout that guards the second factor.
    return user


def site_apps() -> list[str]:
    """Apps installed on the active site. The frontend bundle is bench-wide -
    it holds every app's code, also apps a site doesn't have (another site's,
    or uninstalled - the code stays in apps/) - so the UI offers an app's
    pieces only for these (e.g. its file sources)."""
    site = site_manager.get_active_site()
    return site_manager.get_installed_apps(site) if site else []


async def _auth_user_dump(user: User) -> dict[str, Any]:
    """Full user payload expected by auth UI responses - with the permissions
    the UI may offer (grunt.permissions.perms; ``*`` - everything)."""
    landing = await user_landing(user.name)
    return {
        "permissions": sorted(await user_perms(user.name)),
        "site_only": landing.site_only,
        "home_page": landing.home_page,
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "roles": user.role_names,
        "theme": user.theme,
        "avatar": user.avatar,
        "mfa_enabled": bool(user.mfa_enabled),
        "has_password": bool(user.hashed_password),
        "language": getattr(user, "language", None) or None,
        "timezone": getattr(user, "timezone", None) or None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "apps": site_apps(),
    }


# Self-service registration


async def registration_open() -> bool:
    """Whether a new address may get an account by itself (see :func:`_guard_registration`)."""
    if await db.count("User") == 0:
        return True
    return bool(await db.get_single_value("SystemSettings", "allow_user_registration", False))


async def _guard_registration() -> None:
    """Block self-service registration unless ``allow_user_registration`` is on.

    The very first user is always allowed - that path is the setup wizard /
    ``grunt site create`` bootstrap, not public sign-up.
    """
    if not await registration_open():
        throw(_("Registration of new users is disabled"), "FORBIDDEN")


async def _assign_default_role(user_id: str | None) -> None:
    """Give a freshly registered user the configured ``default_role`` and
    ``default_role_profile`` (if any).

    Runs as SYSTEM - registration happens in a guest context that cannot
    write the admin-only ``User.roles`` table.
    """
    role = await db.get_single_value("SystemSettings", "default_role")
    profile = await db.get_single_value("SystemSettings", "default_role_profile")
    if not (role or profile) or not user_id:
        return

    changes: dict[str, Any] = {}
    if role and await db.exists("Role", {"role_name": role}):
        current = await db.get_all(
            UserRole,
            filters={"parent_name": user_id, "parent_doctype": "User"},
            fields=["role_name"],
            limit=100,
        )
        names = {r.role_name for r in current}
        if role not in names:
            changes["roles"] = [{"role_name": n} for n in names] + [{"role_name": role}]
    if profile and await db.exists("RoleProfile", profile):
        held = await db.get_all(
            "UserRoleProfile",
            filters={"parent_name": user_id, "parent_doctype": "User"},
            pluck="role_profile",
            limit=None,
        )
        if profile not in held:
            changes["role_profiles"] = [{"role_profile": p} for p in [*held, profile]]
    if changes:
        await documents.save_doc("User", user_id, changes, ignore_permissions=True)


async def _apply_signup_approval(user: User) -> bool:
    """Put a freshly self-registered user in the ``pending`` state when
    ``require_signup_approval`` is on, so they can't sign in until an admin
    approves them. A user who manages users (the bootstrap first user, a
    System Manager) is never held.

    Returns True when the user was left pending.
    """
    if await has_perm("grunt.manage_users", user=user.name) or not await db.get_single_value(
        "SystemSettings", "require_signup_approval", False
    ):
        return False

    assert user.id is not None
    await db.set_value("User", user.id, {"signup_state": "pending", "is_active": False})
    user.signup_state = "pending"
    user.is_active = False
    log.info("user.pending_approval", email=user.email)
    return True
