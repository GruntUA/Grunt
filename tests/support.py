"""Shared test doubles.

Not a conftest.py — deliberately a plain module, since conftest.py files get
pytest's special auto-discovery/import handling and this project has already
hit double-import issues from that (see conftest.py:db_session docstring).
A regular module avoids that entirely: import it like any other.
"""

import contextlib
from collections.abc import Generator
from typing import Any

from grunt.local import _user_ctx
lazy from grunt.auth.doctypes.User.user import User
lazy from grunt.permissions.rbac import permission_checker


def make_user(
    email: str,
    roles: list[Any] | None = None,
    is_superadmin: bool = False,
    *,
    name: str | None = None,
) -> User:
    """Build a real, unsaved `User` Document for tests to act as.

    ``is_superadmin=True`` grants full admin rights the same way it does in
    production: by adding the "System Manager" role, not via a stored flag
    (there is no such field on `User` anymore). A role is its name or a
    ``UserRole`` row (a dict with its scope / period).

    Cheap despite being "real": `Document.__init__` only stores the data
    dict on the instance — no DocType/DB lookup happens at construction, so
    this doesn't touch the database (unlike driving a *target* doctype
    through the facade for a core DocType already seeded on the live site —
    see project notes on DocTypeRegistry._lazy_load()).
    """
    from grunt.auth.doctypes.User.user import User as _User

    role_list = list(roles or [])
    if is_superadmin and "System Manager" not in role_list:
        role_list.append("System Manager")
    # Its id is the email unless *name* says otherwise.
    user = _User.with_id(name or email, email=email, first_name="", last_name="")
    # As grunt.auth.users loads a signed-in user: role names, not UserRole rows.
    user.data["role_rows"] = role_list
    return user


@contextlib.contextmanager
def acting_as(user: Any) -> Generator[None]:
    """Run the block as *user* (a ``User`` document), as ``frappe.set_user``.

    Permission checks read the current user from the context, so a user that
    exists only in memory (:func:`make_user`) is checked by acting as them.
    """
    token = _user_ctx.set(user)
    try:
        yield
    finally:
        _user_ctx.reset(token)


async def check_as(user: Any, *args: Any, **kwargs: Any) -> bool:
    """``permission_checker.check(*args)`` acting as *user* (:func:`acting_as`) - the
    check reads the user from the context, as it does for a request."""
    with acting_as(user):
        return await permission_checker.check(*args, **kwargs)


async def require_as(user: Any, *args: Any, **kwargs: Any) -> None:
    """``permission_checker.require(*args)`` acting as *user* (:func:`acting_as`)."""
    with acting_as(user):
        await permission_checker.require(*args, **kwargs)


async def hidden_fields_as(user: Any, doctype: Any) -> frozenset[str]:
    """``permission_checker.hidden_fields(doctype)`` acting as *user* (:func:`acting_as`)."""
    with acting_as(user):
        return await permission_checker.hidden_fields(doctype)


async def read_predicate_as(user: Any, meta: Any) -> Any:
    """``read_predicate(user.name, meta)`` acting as *user* (:func:`acting_as`) - the
    roles of an in-memory user come from the context."""
    from grunt.permissions.query import read_predicate

    with acting_as(user):
        return await read_predicate(user.name, meta)


def access_of(doctype: Any, user: Any) -> Any:
    """``RoleAccess`` of an in-memory *user* (its id and roles)."""
    from grunt.permissions.access import RoleAccess

    return RoleAccess(doctype, user.name, user.role_names)


async def add_users(ctx: Any, *emails: str) -> None:
    """Save an account for each of *emails* (its ``User`` id is the email) -
    for tests where someone must exist to be told (the bell is an account's),
    not about how accounts are named."""
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        for email in emails:
            if not await ctx.db.exists("User", email):
                first = email.split("@", 1)[0]
                await ctx.new_doc(
                    "User", {"name": email, "email": email, "first_name": first, "last_name": "T"}
                )
        await ctx.db._session().commit()


async def my_id(client: Any, headers: dict[str, str]) -> str:
    """The ``User`` id of whoever *headers* sign in (an account registered
    through the API gets a generated id, not its email)."""
    r = await client.get("/api/v1/method/grunt.auth.user_api.whoami", headers=headers)
    assert r.status_code == 200, r.text
    return str(r.json()["data"]["id"])
