"""Maintenance-mode guard: no INSERT/UPDATE/DELETE/DDL reaches a site's database
while the site is read-only (:mod:`grunt.site.maintenance`).

A listener on every site engine looks at each statement before it is sent.
It is on only in the processes that serve users - the web server and the task
worker (:func:`enable_guard_for_process`); ``grunt migrate``, ``grunt db
backup`` and the other CLI commands *are* the maintenance and write freely.

Refused statements raise :class:`~grunt.site.maintenance.MaintenanceModeError`
- HTTP 503 ``MAINTENANCE``. Code that must write while the mode is on (login,
logout) runs inside :func:`grunt.site.maintenance.allow_writes`.
"""

import re

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from grunt.site import maintenance
from grunt.site.manager import site_manager

# The first keyword of a statement, after leading blanks and comments.
_LEADING = re.compile(r"\s*(?:(?:--[^\n]*\n|/\*.*?\*/)\s*)*([A-Za-z]+)", re.DOTALL)
WRITE_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "REPLACE",
        "UPSERT",
        "MERGE",
        "CREATE",
        "ALTER",
        "DROP",
        "TRUNCATE",
    }
)

_process_enabled = False


def enable_guard_for_process() -> None:
    """Guard every site engine of this process (web server, task worker)."""
    global _process_enabled
    if _process_enabled:
        return
    _process_enabled = True
    site_manager.on_engine(install_write_guard)


def guard_enabled() -> bool:
    return _process_enabled


def is_write(statement: str) -> bool:
    match = _LEADING.match(statement)
    return bool(match) and match.group(1).upper() in WRITE_KEYWORDS


def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
    if not _process_enabled or maintenance.writes_allowed():
        return
    # The flag first: a cached lookup, cheaper than the regex.
    if maintenance.is_active() and is_write(statement):
        raise maintenance.MaintenanceModeError()


def install_write_guard(engine: AsyncEngine) -> None:
    """Refuse writes on *engine* while its site is in maintenance. Idempotent."""
    sync = engine.sync_engine
    if not event.contains(sync, "before_cursor_execute", _before_cursor_execute):
        event.listen(sync, "before_cursor_execute", _before_cursor_execute)


def uninstall_write_guard(engine: AsyncEngine) -> None:
    sync = engine.sync_engine
    if event.contains(sync, "before_cursor_execute", _before_cursor_execute):
        event.remove(sync, "before_cursor_execute", _before_cursor_execute)
