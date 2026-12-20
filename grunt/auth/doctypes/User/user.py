"""User DocType controller - validation, self-edit guard, built-in identities.

Account services (lookups, lockout) live in ``grunt.auth.users``, password
hashing in ``grunt.auth.passwords``, the HTTP endpoints in
``grunt.auth.user_api`` (method paths ``grunt.auth.user_api.<name>``).
JWT access tokens live in ``grunt.auth.service``; per-device sessions and their
refresh tokens in ``grunt.auth.doctypes.UserSession``.
"""

import re as _re
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from typing import Any

from grunt.auth.addresses import email_taken, normalize_email
from grunt.auth.constants import GUEST_USER_ID, SYSTEM_USER_ID
from grunt.auth.doctypes.RoleProfile.role_profile import with_profile_roles
from grunt.auth.doctypes.UserRole.user_role import ROLE_ROW_FIELDS, UserRole, plain_role_row
from grunt.auth.doctypes.UserRoleProfile.user_role_profile import UserRoleProfile
from grunt.auth.password_policy import enforce_password_policy
from grunt.auth.passwords import hash_password, verify_password
from grunt.db.api import GruntDB
from grunt.document.base import Document
from grunt.document.schema import Schema
from grunt.errors import throw
from grunt.i18n import N_, _
from grunt.local import _user_ctx, active_role_rows, use_system_user
from grunt.log import log
from grunt.permissions.perms import has_perm
from grunt.utils.attr_dict import AttrDict

_db = GruntDB()  # stateless: reads through the context's session

# When a non-privileged user saves their *own* record via the generic form (the
# "All" permission row lets them), these fields must not change. Roles live in
# the `roles` child table and are guarded separately. Privileged callers
# (System Manager) and internal/system code bypass this.
#
# Two tiers:
#  * _GUARDED - user-meaningful privileged fields; changing one is a real
#    escalation attempt, so reject loudly and name the field.
#  * _SILENT_RESET - framework-managed / read-only fields the form just echoes
#    back; a stale echo is not an attack, so quietly restore the stored value
#    instead of failing the whole save.
_GUARDED_USER_FIELDS: dict[str, str] = {
    "email": N_("Email"),
    "is_active": N_("Active"),
    "signup_state": N_("Signup state"),
    "password": N_("Password"),
    "storage_quota_mb": N_("Personal space quota, MB"),
}
_SILENT_RESET_USER_FIELDS: frozenset[str] = frozenset(
    {
        "hashed_password",
        "mfa_enabled",
        "mfa_secret",
        "mfa_backup_codes",
        "login_attempts",
        "locked_until",
        "last_login",
        "reset_token",
        "reset_token_expires_at",
        # The email changes only through its confirmation (grunt.auth.email_change).
        "pending_email",
        "email_change_token",
        "email_change_expires_at",
    }
)

# Document Controller


class User(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    last_name: str  # Last name
    first_name: str  # First name
    middle_name: str | None = None  # Patronymic
    full_name: str | None = None  # Full name
    avatar: str | None = None  # Profile photo
    email: str  # Email
    pending_email: str | None = None  # New email (awaiting confirmation)
    phone: str | None = None  # Phone
    birth_date: date | None = None  # Date of birth
    gender: str | None = None  # Gender
    timezone: str | None = None  # Time zone
    last_login: datetime | None = None  # Last login
    bio: str | None = None  # Short bio
    is_active: bool | None = None  # Active
    signup_state: str | None = None  # Registration state
    password: str | None = None  # Set password
    hashed_password: str | None = None  # Password hash
    password_changed_at: datetime | None = None  # Password changed
    login_after: time | None = None  # Sign in from
    login_before: time | None = None  # Sign in until
    allowed_ips: str | None = None  # Allowed IP addresses
    storage_quota_mb: int | None = None  # Personal space quota, MB
    mfa_enabled: bool | None = None  # MFA enabled
    mfa_secret: str | None = None  # MFA secret
    mfa_backup_codes: Any | None = None  # Backup code hashes
    mfa_backup_display: str | None = None  # Backup codes
    login_attempts: int | None = None  # Failed login attempts
    locked_until: datetime | None = None  # Account locked until
    theme: str | None = None  # Theme
    language: str | None = None  # Language
    notification_digest: str | None = None  # Email digest
    follow_created: bool | None = None  # Follow documents I create
    follow_commented: bool | None = None  # Follow documents I comment on
    follow_assigned: bool | None = None  # Follow documents assigned to me
    follow_shared: bool | None = None  # Follow documents shared with me
    reset_token: str | None = None  # Password reset token
    reset_token_expires_at: datetime | None = None  # Reset token expiry
    email_change_token: str | None = None  # Email change token
    email_change_expires_at: datetime | None = None  # Email change token expiry
    role_profiles: list[UserRoleProfile] = []  # Role profiles
    roles: list[UserRole] = []  # Roles

    # end: auto-generated types

    """DocType controller for User.

    Handles lifecycle hooks when User documents are created or updated
    through the generic document API (form, import, etc.).
    """

    # A user is named by their id (#357) - a stored or acting user always has
    # one; only a document not saved yet has none ("").
    @property
    def name(self) -> str:
        return self._system("name") or ""

    @property
    def id(self) -> str:
        """Same as ``name``."""
        return self.name

    @classmethod
    def with_id(cls, user_id: str, **fields: Any) -> User:
        """A ``User`` named *user_id* - the generated constructor takes no system
        fields (an in-memory identity: the system, a guest, a test)."""
        user = cls(**fields)
        user.data["name"] = user_id
        return user

    @property
    def role_names(self) -> list[str]:
        """Role names, whether ``roles`` holds the loaded names (an authenticated
        user) or the UserRole child rows (a document being saved)."""
        rows = self.data.get("role_rows")  # set by grunt.auth.users, not a field
        if rows is None:
            rows = self.roles or []
        return list(dict.fromkeys(str(r.get("role_name")) for r in active_role_rows(rows)))

    def has_role(self, *roles: str) -> bool:
        """True if the user holds any of *roles*."""
        return any(r in roles for r in self.role_names)

    async def validate(self) -> None:
        if not self.email:
            raise ValueError(_("Email is required"))
        if not self.first_name:
            raise ValueError(_("First name is required"))
        if not self.last_name:
            raise ValueError(_("Last name is required"))
        # One account per address, whatever its case: stored normalized, so the
        # unique index holds it too; checked here for a readable error.
        self.email = normalize_email(self.email)
        if await email_taken(self.email, except_user=self.name or None):
            throw(_("This email is already used by another account"), "CONFLICT")
        if "roles" in self.data:
            _validate_role_rows(self.roles or [])
        await self._enforce_self_edit_scope()

    async def _enforce_self_edit_scope(self) -> None:
        """Restrict what a non-privileged user may change on their own record.

        The ``{"role": "All", "match": "name == user"}`` permission on User lets
        any authenticated user save *their own* profile via the generic form.
        This keeps that to profile fields only - roles, activation,
        password and MFA state stay admin-only. System Manager and
        internal/system code (registration, fixtures, ``_assign_default_role``)
        are unrestricted.
        """
        current = _user_ctx.get()
        if current is None or not getattr(current, "id", None):
            return
        if await has_perm("grunt.manage_users", user=current.name):
            return
        if await _is_internal_context():
            return
        if not self.name:
            throw(_("Not permitted to create users"), "FORBIDDEN")

        # Roles are only in the merged payload when the client actually submitted
        # the child table (see the update pipeline) - so key presence == an attempt.
        if "roles" in self.data:
            # The whole assignment counts - a scope or a period is as much a
            # privilege as the role itself, and so is where it came from: a
            # row taken off its profile would outlive the profile.
            stored = await _db.get_all(
                "UserRole",
                filters={"parent_name": self.name, "parent_doctype": "User"},
                fields=[*ROLE_ROW_FIELDS, "role_profile"],
                limit=500,
            )
            if _assignments(self.roles or []) != _assignments(stored):
                throw(_("Not permitted to change roles"), "FORBIDDEN")
        if "role_profiles" in self.data and set(_profile_names(self.role_profiles or [])) != set(
            await self._stored_profiles()
        ):
            throw(_("Not permitted to change roles"), "FORBIDDEN")

        # Framework-managed fields the form only echoes back - quietly restore
        # the stored value rather than failing the save.
        for field in _SILENT_RESET_USER_FIELDS:
            if field in self.data:
                self.data[field] = await _db.get_value("User", self.name, field)

        # User-meaningful privileged fields - changing one is an escalation
        # attempt: reject and say exactly which field.
        for field, label in _GUARDED_USER_FIELDS.items():
            if field not in self.data:
                continue
            if field == "password":
                if self.password:
                    throw(
                        _("Not permitted to set the password; use the Change password action"),
                        "FORBIDDEN",
                    )
                continue
            stored = await _db.get_value("User", self.name, field)
            if field == "email":  # validate() has normalized the submitted one
                stored = normalize_email(stored)
            if _norm_scalar(self.data.get(field)) != _norm_scalar(stored):
                throw(
                    _("Not permitted to change the field “%(field)s”") % {"field": _(label)},
                    "FORBIDDEN",
                )

    async def before_save(self) -> None:
        """Construct full_name from components."""
        parts = [self.last_name, self.first_name, self.middle_name]
        self.full_name = " ".join([p.strip() for p in parts if p and p.strip()])
        await self._publish_avatar_file()
        await self._apply_role_profiles()

    async def _apply_role_profiles(self) -> None:
        """Rebuild the roles copied from the user's profiles (``UserRole.role_profile``)
        whenever the roles or the profiles are saved."""
        if "roles" not in self.data and "role_profiles" not in self.data:
            return
        if "role_profiles" in self.data:
            profiles = _profile_names(self.role_profiles or [])
        else:
            profiles = await self._stored_profiles()
        roles: list[UserRole] | list[AttrDict]
        if "roles" in self.data:
            roles = list(self.roles or [])
        elif self.name:
            roles = await _db.get_all(
                "UserRole",
                filters={"parent_name": self.name, "parent_doctype": "User"},
                fields=[*ROLE_ROW_FIELDS, "role_profile"],
                limit=500,
                order_by="idx",
                order="asc",
            )
        else:
            roles = []
        rebuilt = await with_profile_roles(roles, profiles)
        if "roles" in self.data or _role_rows(rebuilt) != _role_rows(roles):
            self.roles = rebuilt

    async def _stored_profiles(self) -> list[str]:
        if not self.name:
            return []
        return await _db.get_all(
            "UserRoleProfile",
            filters={"parent_name": self.name, "parent_doctype": "User"},
            pluck="role_profile",
            limit=None,
            order_by="idx",
            order="asc",
        )

    async def _publish_avatar_file(self) -> None:
        """A profile photo is shown to colleagues (user pickers, comments,
        activity), so the avatar's File must be public - otherwise, now that
        file URLs are signed only for readers of the file, a user could not see
        anyone else's avatar (they cannot read another user's User row). Only
        the avatar file is published; other User attachments stay private.
        """
        avatar = self.avatar
        if not isinstance(avatar, str) or "get_content?file_id=" not in avatar:
            return

        m = _re.search(r"get_content\?file_id=([A-Za-z0-9_-]+)", avatar)
        if not m:
            return
        file_id = m.group(1)
        try:
            row = await _db.get_value("File", file_id, ["owner", "is_public"], as_dict=True)
            if not row:
                return
            # SECURITY: publish ONLY a file the saving user owns. Without this an
            # attacker could set their own avatar to someone else's private
            # file_id and flip it world-readable (IDOR) - re-opening the very
            # signed-URL protection this hook relies on.
            if row.get("owner") != self.name:
                return
            if not row.get("is_public"):
                await _db.set_value("File", file_id, "is_public", True)
        except Exception:
            # A missing/renamed file must not block saving the profile.
            log.debug("user.avatar_publish_skipped", file_id=file_id)

    async def before_insert(self) -> None:
        # If a plain-text password was passed through the generic API, hash it.
        raw = self.password
        if raw:
            if not await _is_internal_context():
                # Interactive create (admin form / import) - hold it to policy.
                # The register_* endpoints already checked before reaching here.

                await enforce_password_policy(str(raw))
            self.hashed_password = await hash_password(str(raw))
            self.password_changed_at = datetime.now(UTC)
            self.data.pop("password", None)
        # Restored from the trash, which keeps no secrets: MFA without its
        # secret would lock the user out - they set it up again.
        if self.mfa_enabled and not self.mfa_secret:
            self.mfa_enabled = False

    async def check_password(self, plain: str) -> bool:
        """Return True if plain matches the stored hashed password."""
        return await verify_password(plain, self.hashed_password or "")


class UserPublic(Schema):
    """Fields safe to return from whoami/register/list_users_api."""

    fields = ("id", "name", "email", "full_name", "avatar", "roles")


# Convenience system-user singleton for internal tasks. Admin rights come from
# holding the "System Manager" role, same as any other user - no special-case
# bypass for this identity.
SYSTEM_USER = User.with_id(
    SYSTEM_USER_ID,
    email="system@grunt.local",
    first_name="System",
    last_name="",
    full_name="System",
    # In the auth context `roles` holds role names, not UserRole rows (grunt.auth.users).
    roles=["System Manager"],  # pyright: ignore[reportArgumentType]
    is_active=True,
    theme="system",
    language="uk",
)
use_system_user(SYSTEM_USER)


# Anonymous visitors of the public site (form submissions, uploads) act as
# this identity - the Guest role's permissions only.
GUEST_USER = GUEST_USER_ID


def guest_user() -> User:
    return User.with_id(
        GUEST_USER,
        email="guest@grunt.local",
        first_name="Guest",
        last_name="",
        full_name="Guest",
        roles=["Guest"],  # pyright: ignore[reportArgumentType] - role names, as above
        is_active=True,
    )


def _profile_names(rows: Sequence[UserRoleProfile]) -> list[str]:
    """Profile names of ``role_profiles`` rows, in order, each once."""
    return list(dict.fromkeys(r.role_profile for r in rows if r.role_profile))


def _role_rows(rows: Sequence[UserRole | dict[str, Any]]) -> list[tuple[str, ...]]:
    """Role assignment rows as comparable values, with the profile each came from."""
    return [
        (*(str(v or "") for v in plain_role_row(r).values()), str(r.get("role_profile") or ""))
        for r in rows
    ]


def _assignments(rows: Sequence[UserRole | dict[str, Any]]) -> list[tuple[str, ...]]:
    """Role assignment rows compared as a set (order and row ids don't matter)."""
    return sorted(_role_rows(rows))


def _validate_role_rows(rows: Sequence[UserRole]) -> None:
    """A scope names both the DocType and the record; a period ends after it starts."""
    for row in rows:
        role = row.get("role_name") or ""
        if bool(row.get("scope_doctype")) != bool(row.get("scope_value")):
            throw(
                _("Role “%(role)s”: a scope needs both the document type and the document")
                % {"role": _(role)},
                "VALIDATION_ERROR",
            )
        start, end = row.get("valid_from"), row.get("valid_to")
        if start and end and str(end)[:10] < str(start)[:10]:
            throw(
                _("Role “%(role)s”: “Valid to” is before “Valid from”") % {"role": _(role)},
                "VALIDATION_ERROR",
            )


def _norm_scalar(value: Any) -> str:
    """Loose scalar comparison key for _enforce_self_edit_scope - treats
    None / "" / whitespace as equal and compares everything else by string."""
    if value is None:
        return ""
    return str(value).strip()


async def _is_internal_context() -> bool:
    """True when the active context is the internal SYSTEM_USER (bootstrap,
    fixtures, registration flows) or has no user at all - those paths must not
    be blocked by the interactive password policy."""
    current = _user_ctx.get()
    return not current or current.name == SYSTEM_USER.name
