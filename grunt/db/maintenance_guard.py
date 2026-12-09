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

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from grunt.site import maintenance
from grunt.site.manager import site_manager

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


def _first_word(statement: str) -> str:
    """The first word of *statement*, after leading blanks and SQL comments.

    A plain scan, not a regular expression: a crafted run of comments must not
    make the check backtrack (it runs on every statement).
    """
    i, n = 0, len(statement)
    while i < n:
        if statement[i].isspace():
            i += 1
        elif statement.startswith("--", i):
            end = statement.find("\n", i)
            if end == -1:
                return ""
            i = end + 1
        elif statement.startswith("/*", i):
            end = statement.find("*/", i + 2)
            if end == -1:
                return ""
            i = end + 2
        else:
            break
    start = i
    while i < n and statement[i].isalpha():
        i += 1
    return statement[start:i]


def is_write(statement: str) -> bool:
    return _first_word(statement).upper() in WRITE_KEYWORDS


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
