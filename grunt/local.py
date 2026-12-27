"""Shared ContextVar storage for Grunt request context.

Both ``grunt.api.context`` and ``grunt.app`` import these objects so that
setting session / engine / user in one place is immediately visible everywhere.
"""

from collections.abc import AsyncGenerator, Generator, Iterable, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.auth.constants import GUEST_USER_ID
from grunt.errors import ApplicationError
from grunt.i18n import _
lazy from grunt.site.manager import site_manager

_session_ctx: ContextVar[AsyncSession | None] = ContextVar("grunt_session", default=None)
_engine_ctx: ContextVar[AsyncEngine | None] = ContextVar("grunt_engine", default=None)
# The ``User`` document the context runs as. Below the auth layer nothing reads
# it as a document: the user is their id (:func:`session_user`) and roles
# (:func:`session_roles`), as in Frappe. ``grunt.get_user()`` hands out the
# document itself (``ContextAPI.get_user`` in ``grunt.app.context_api``).
_user_ctx: ContextVar[Any] = ContextVar("grunt_user", default=None)
_site_ctx: ContextVar[str | None] = ContextVar("grunt_site", default=None)
_messages_ctx: ContextVar[list[dict] | None] = ContextVar("grunt_messages", default=None)
_bootstrap_ctx: ContextVar[bool] = ContextVar("grunt_bootstrap", default=False)
# Writes in this context notify no one: no notification rules, outgoing webhooks
# or follower updates (DataImport.mute_notifications - a bulk import).
_muted_ctx: ContextVar[bool] = ContextVar("grunt_notifications_muted", default=False)
# The app on whose behalf writes in this context are made (an integration
# syncing data, or a user accepting its suggestion) - recorded on versions.
_change_source_ctx: ContextVar[str | None] = ContextVar("grunt_change_source", default=None)


# Context accessors
# Module-level helpers so any layer can read the active request context directly
# (without routing through a GruntApp facade method). The facade keeps thin
# ``_require_*`` method wrappers around these for backward compatibility.


def in_bootstrap() -> bool:
    """Whether the context is bootstrapping a site (events don't fire then)."""
    return _bootstrap_ctx.get()


def notifications_muted() -> bool:
    """Whether writes in this context skip notifications and webhooks."""
    return _muted_ctx.get()


@contextmanager
def muted_notifications(muted: bool = True) -> Generator[None]:
    """Inside the block, document writes trigger no notification rules, outgoing
    webhooks or follower notifications (``muted=False`` - a no-op)."""
    token = _muted_ctx.set(muted or _muted_ctx.get())
    try:
        yield
    finally:
        _muted_ctx.reset(token)


def change_source() -> str | None:
    """The app writes in this context are made on behalf of (``None`` - a plain edit)."""
    return _change_source_ctx.get()


@contextmanager
def with_change_source(source: str | None) -> Generator[None]:
    """Inside the block, versions of saved documents name *source* as their origin."""
    token = _change_source_ctx.set(source)
    try:
        yield
    finally:
        _change_source_ctx.reset(token)


def require_session() -> AsyncSession:
    """Return the active session or raise if none is bound to the context."""
    s = _session_ctx.get()
    if s is None:
        raise RuntimeError(
            "grunt: no active session — are you inside a request context or lifecycle hook?"
        )
    return s


def require_engine() -> AsyncEngine:
    """Return the active engine, falling back to the active site's engine."""
    e = _engine_ctx.get()
    if e is None:
        # Fallback: get the engine for the active site. This handles internal
        # service calls (auth, email, etc.) that set the context with engine=None
        # because they run outside GruntRouter.

        try:
            return site_manager.get_engine(site_manager.get_active_site())
        except Exception:
            raise RuntimeError("grunt: no active engine.") from None
    return e


def session_user() -> str | None:
    """``User.name`` of the user the context runs as - their stable id, not
    their email; ``None`` without one."""
    user = _user_ctx.get()
    return None if user is None else user.name


def require_session_user() -> str:
    """:func:`session_user`, or raise if no user is bound to the context."""
    user = session_user()
    if user is None:
        raise RuntimeError("grunt: no active user.")
    return user


def active_role_rows(rows: Iterable[Any], on: date | None = None) -> list[dict[str, Any]]:
    """The role assignments of *rows* (``UserRole`` rows or bare role names) in
    force *on* a day (today by default): outside ``valid_from..valid_to`` a row
    gives no role at all. Decided on every call, never cached - an assignment
    lapses at midnight, not on the next write to the user."""
    day = on or date.today()
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, str):
            out.append({"role_name": row})
            continue
        if not row.get("role_name"):
            continue
        start, end = _as_date(row.get("valid_from")), _as_date(row.get("valid_to"))
        if (start is None or start <= day) and (end is None or day <= end):
            out.append(row)
    return out


def _as_date(value: Any) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def session_role_rows() -> list[dict[str, Any]]:
    """Role assignments in force of the user the context runs as - with their
    scope (``scope_doctype`` / ``scope_value``) when loaded with it."""
    user = _user_ctx.get()
    if user is None:
        return []
    data = getattr(user, "data", None)
    rows = data.get("role_rows") if isinstance(data, dict) else None
    if rows is None:
        rows = getattr(user, "roles", None) or []
        # A User document holds its UserRole rows as documents: their rows.
        rows = [r if isinstance(r, str | Mapping) else getattr(r, "data", r) for r in rows]
    return active_role_rows(rows)


#: ``User.data`` key - the request authenticated with a read-only API key.
READ_ONLY_KEY = "_api_read_only"


def session_read_only() -> bool:
    """The user the context runs as came with a read-only API key - nothing
    may be created, changed or deleted in this request."""
    user = _user_ctx.get()
    data = getattr(user, "data", None)
    return bool(isinstance(data, dict) and data.get(READ_ONLY_KEY))


def session_roles() -> list[str]:
    """Role names of the user the context runs as (``[]`` without one)."""
    return list(dict.fromkeys(r["role_name"] for r in session_role_rows()))


def clear_context() -> None:
    """Clear all context variables (on request end)."""
    _session_ctx.set(None)
    _user_ctx.set(None)
    _engine_ctx.set(None)
    _site_ctx.set(None)
    _messages_ctx.set(None)


@contextmanager
def bound_session(session: AsyncSession, engine: AsyncEngine) -> Generator[None]:
    """Bind *session* / *engine* for the block - no user: for framework work that
    reads and writes tables on no one's behalf (metrics, cache invalidation)."""
    tokens = (_session_ctx.set(session), _engine_ctx.set(engine), _user_ctx.set(None))
    try:
        yield
    finally:
        _session_ctx.reset(tokens[0])
        _engine_ctx.reset(tokens[1])
        _user_ctx.reset(tokens[2])


@contextmanager
def rebound(session: AsyncSession, engine: AsyncEngine | None = None) -> Generator[None]:
    """Bind *session* (and *engine*, else the one in context) for the block,
    keeping the user the context runs as."""
    tokens = (
        _session_ctx.set(session),
        _engine_ctx.set(engine if engine is not None else _engine_ctx.get()),
    )
    try:
        yield
    finally:
        _session_ctx.reset(tokens[0])
        _engine_ctx.reset(tokens[1])


# The internal system identity (the ``SYSTEM_USER`` document) - registered by
# grunt.auth.doctypes.User.user, so this module never imports the auth layer.
_system_user: Any = None


def use_system_user(user: Any) -> None:
    """Register the document :func:`as_system` runs as."""
    global _system_user
    _system_user = user


@contextmanager
def as_system(
    session: AsyncSession | None = None, engine: AsyncEngine | None = None
) -> Generator[None]:
    """Run the block as the internal system identity - ``grunt.system_context``
    for the layers below the facade; without a *session* - the one in context.
    Refuses to run without the identity registered rather than run as nobody."""
    if _system_user is None:
        raise RuntimeError("grunt: the system user is not registered (grunt.auth not loaded)")
    tokens = (
        _session_ctx.set(session if session is not None else require_session()),
        _engine_ctx.set(engine if engine is not None else _engine_ctx.get()),
        _user_ctx.set(_system_user),
    )
    try:
        yield
    finally:
        _session_ctx.reset(tokens[0])
        _engine_ctx.reset(tokens[1])
        _user_ctx.reset(tokens[2])


@asynccontextmanager
async def system_context(
    session: AsyncSession | None = None, engine: AsyncEngine | None = None
) -> AsyncGenerator[None]:
    """``async with`` form of :func:`as_system` - ``grunt.system_context`` for the
    layers below the facade. Without a *session* - the one in context: a block
    that steps past ``documents.*`` guards inside a request or hook is just
    ``async with system_context():``. Only ``documents.*`` (and what calls it)
    checks rights - ``grunt.db`` never does, so it needs no system context."""
    with as_system(session, engine):
        yield


# Who a permission-free call (``ignore_permissions=True``) acts for: rights are
# checked as the system, but what it writes is stamped with this user.
_actor_ctx: ContextVar[str | None] = ContextVar("grunt_actor", default=None)


@contextmanager
def ignoring_permissions() -> Generator[None]:
    """Run the block past the permission checks (as the system) while writes
    keep the name of the user it runs for - ``owner``, ``modified_by`` and the
    version author (:func:`stamp_user`). Without a real user in context
    (login, a public form, a background task) they stay the system's.

    ``documents.new_doc(..., ignore_permissions=True)`` and the like - so the
    bypass is spelled out at the call that needs it, as in Frappe."""
    actor = _actor_ctx.get() or session_user()
    if actor in (None, GUEST_USER_ID) or actor == getattr(_system_user, "name", None):
        actor = None
    token = _actor_ctx.set(actor)
    try:
        with as_system():
            yield
    finally:
        _actor_ctx.reset(token)


def stamp_user(user: str) -> str:
    """The user a write by *user* is stamped with: under
    :func:`ignoring_permissions` the system acts for someone - them."""
    actor = _actor_ctx.get()
    if actor and user == getattr(_system_user, "name", None):
        return actor
    return user


def user_id() -> str:
    """``User.name`` of the user the request or task runs as - a 401 without one.
    Their mail address is ``grunt.get_user().email``, not this."""
    user = session_user()
    if user is None:
        raise ApplicationError(_("Authentication required"), code="UNAUTHORIZED")
    return user


def bind(session: AsyncSession, engine: AsyncEngine | None = None, user: Any = None) -> tuple:
    """Bind *session* / *engine* (else the one in context) / *user* (a ``User``
    document); the tokens restore the previous state (:func:`unbind`)."""
    return (
        _session_ctx.set(session),
        _engine_ctx.set(engine if engine is not None else _engine_ctx.get()),
        _user_ctx.set(user),
    )


def unbind(tokens: tuple) -> None:
    """Restore the context :func:`bind` changed."""
    _session_ctx.reset(tokens[0])
    _engine_ctx.reset(tokens[1])
    _user_ctx.reset(tokens[2])
