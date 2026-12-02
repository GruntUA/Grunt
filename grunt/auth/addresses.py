"""A user's id and their mail address are different things (#357): ``User.name``
names the account and never changes, ``User.email`` is where their letters go
and may. Code that holds one and needs the other asks here.

Reads past permissions: a sender resolves the recipient, who it may not read.

An address is stored and looked up normalized (:func:`normalize_email`), so
``Ivan@Example.com`` and ``ivan@example.com`` are one account (#357, stage 5).
"""

import re
from collections.abc import Iterable

from grunt.db.api import GruntDB

_db = GruntDB()

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(address: str | None) -> str:
    """How an address is stored on ``User.email`` and looked up: trimmed and in
    lower case - mail systems treat the case of an address as insignificant."""
    return (address or "").strip().lower()


def is_valid_email(address: str | None) -> bool:
    """A plausible mail address (``local@domain.tld``, no spaces)."""
    return bool(_EMAIL_RE.match(normalize_email(address)))


async def email_taken(email: str, *, except_user: str | None = None) -> bool:
    """True when *email* (any case) is another account's address."""
    filters: dict[str, object] = {"email": normalize_email(email)}
    if except_user:
        filters["name__ne"] = except_user
    return bool(await _db.exists("User", filters))


async def users_for_addresses(addresses: Iterable[str]) -> dict[str, str]:
    """``{address: User.name}`` for the *addresses* that belong to an account
    (an outside address has no entry)."""
    given = {a for a in addresses if a}
    wanted = sorted({normalize_email(a) for a in given})
    if not wanted:
        return {}
    rows = await _db.get_all(
        "User", filters={"email__in": wanted}, fields=["name", "email"], limit=None
    )
    by_email = {normalize_email(r.email): str(r.name) for r in rows}
    return {a: by_email[normalize_email(a)] for a in given if normalize_email(a) in by_email}


async def user_for_address(address: str) -> str | None:
    """``User.name`` of the account *address* belongs to, or None."""
    return (await users_for_addresses([address])).get(address)


async def addresses_of(users: Iterable[str]) -> dict[str, str]:
    """``{User.name: email}`` for the *users* that exist and have an address."""
    wanted = sorted({u for u in users if u})
    if not wanted:
        return {}
    rows = await _db.get_all(
        "User", filters={"name__in": wanted}, fields=["name", "email"], limit=None
    )
    return {str(r.name): str(r.email) for r in rows if r.email}


async def address_of(user: str) -> str | None:
    """The mail address of account *user*, or None."""
    return (await addresses_of([user])).get(user)
