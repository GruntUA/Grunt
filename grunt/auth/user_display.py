"""How a user is shown to people: ``id -> name + email + avatar`` (#357).

References to a user (``owner``, ``modified_by``, Link->User, journals) store
the account's id - a random hash nobody recognises. Everything a person reads
(lists, timelines, print, exports, notifications) shows the account's full
name instead; this module is the one place that turns ids into that.

Batch by design: one query for any number of ids. Service identities
(``system``, ``guest``) have no account row and get a translated label. An id
with no account (a deleted user) is shown as is.
"""

from dataclasses import asdict, dataclass
from typing import Any

from grunt.auth.constants import GUEST_USER_ID, SYSTEM_USER_ID
from grunt.i18n import pgettext
lazy from grunt.auth.users import get_users_by_ids


@dataclass(frozen=True, slots=True)
class UserDisplay:
    """What a person sees for one user reference."""

    id: str
    name: str
    email: str | None = None
    avatar: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _service_user(user_id: str) -> UserDisplay | None:
    if user_id == SYSTEM_USER_ID:
        return UserDisplay(id=user_id, name=pgettext("user", "System"))
    if user_id == GUEST_USER_ID:
        return UserDisplay(id=user_id, name=pgettext("user", "Guest"))
    return None


async def resolve_users(ids: Any) -> dict[str, UserDisplay]:
    """Display data for every id in *ids* (any iterable; blanks skipped).

    Every non-empty id is in the result: an unknown one maps to itself, so
    callers can index without a fallback.
    """
    wanted = {str(i) for i in ids if i}
    out: dict[str, UserDisplay] = {}
    lookup: list[str] = []
    for user_id in wanted:
        service = _service_user(user_id)
        if service:
            out[user_id] = service
        else:
            lookup.append(user_id)
    if lookup:
        rows = await get_users_by_ids(lookup, fields=["name", "full_name", "email", "avatar"])
        for r in rows:
            user_id = str(r.name)
            out[user_id] = UserDisplay(
                id=user_id,
                name=r.full_name or r.email or user_id,
                email=r.email or None,
                avatar=r.avatar or None,
            )
    for user_id in lookup:
        out.setdefault(user_id, UserDisplay(id=user_id, name=user_id))
    return out


async def user_names(ids: Any) -> dict[str, str]:
    """``id -> full name`` for every id in *ids* (see :func:`resolve_users`)."""
    return {k: v.name for k, v in (await resolve_users(ids)).items()}


async def user_name(user_id: str | None) -> str:
    """One user's display name; ``""`` for no user."""
    if not user_id:
        return ""
    return (await user_names([user_id]))[str(user_id)]


async def name_user_columns(rows: Any, columns: Any, *, distinct: Any = ()) -> None:
    """Replace the user ids in *columns* of *rows* with full names, in place -
    exports and reports show people, not ids (#357, Q4). In the *distinct*
    columns (a grouping) namesakes stay apart: the second gets its id appended."""
    columns = list(columns)
    if not rows or not columns:
        return
    names = await user_names(row.get(c) for row in rows for c in columns)
    labels = {c: _distinct_labels(names, (row.get(c) for row in rows)) for c in distinct}
    for row in rows:
        for c in columns:
            value = row.get(c)
            if value:
                row[c] = labels.get(c, names).get(str(value), value)


def _distinct_labels(names: dict[str, str], values: Any) -> dict[str, str]:
    """``id -> label`` for *values*, one label per id: a name already taken by
    another id gets the id appended."""
    out: dict[str, str] = {}
    for value in dict.fromkeys(str(v) for v in values if v):
        label = names.get(value, value)
        out[value] = f"{label} ({value})" if label in out.values() else label
    return out


AUDIT_USER_COLUMNS = ("owner", "modified_by")


def user_columns(fields: Any, present: Any) -> list[str]:
    """Which of the *present* column names hold a user id: the audit columns
    and Link->User fields among *fields*."""
    present = set(present)
    linked = {f.fieldname for f in fields if f.has_trait("link") and f.options == "User"}
    return [c for c in present if c in linked or c in AUDIT_USER_COLUMNS]
