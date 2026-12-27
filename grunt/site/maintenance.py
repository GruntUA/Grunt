"""Maintenance mode: a site is read-only while ``sites/<site>/maintenance.json`` exists.

The flag lives in a file, not in the database, so it can be read while a
migration holds the database and is shared by every process of the bench
(web workers, the task worker, the CLI). Reads are cached per process: the
file is ``stat``-ed at most once per :data:`STAT_INTERVAL` seconds per site and
parsed again only when its ``mtime`` changes.

Writes are stopped by the database guard (:mod:`grunt.db.maintenance_guard`);
code that must write while the mode is on (login, logout, turning the mode
off) runs inside :func:`allow_writes`.
"""

import asyncio
import fcntl
import json
import os
import re
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from grunt.errors import ApplicationError
from grunt.i18n import _
from grunt.log import log
from grunt.site.manager import current_site, site_manager

FILE_NAME = "maintenance.json"
#: How often (seconds) waiting work looks again whether the mode has ended.
POLL_INTERVAL = 5.0
#: How often (seconds) a process looks at the flag file of one site.
STAT_INTERVAL = 1.0

Source = Literal["update", "manual"]


@dataclass(frozen=True)
class MaintenanceState:
    enabled_at: str
    message: str
    source: Source
    by: str


class MaintenanceModeError(ApplicationError):
    """A write was refused because the site is in maintenance mode (HTTP 503)."""

    def __init__(self, message: str = "", title: str = "") -> None:
        super().__init__(message or default_message(), code="MAINTENANCE", title=title)


def default_message() -> str:
    return _("Maintenance in progress, changes cannot be saved. Please try again in a few minutes.")


# site -> (checked_at, mtime_ns or None, state)
_cache: dict[str, tuple[float, int | None, MaintenanceState | None]] = {}
_monotonic = time.monotonic


def path(site: str) -> Path:
    """The flag file of *site*."""
    return site_manager.sites_dir / site / FILE_NAME


def reset_cache() -> None:
    global _fallback_site
    _cache.clear()
    _fallback_site = None


_UNREADABLE = MaintenanceState(enabled_at="", message="", source="manual", by="")


def _read(file: Path) -> MaintenanceState:
    try:
        data = json.loads(file.read_text())
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as exc:
        # A flag that cannot be read still means "maintenance": the careful side.
        log.warning("maintenance.flag_unreadable", path=str(file), error=str(exc))
        return _UNREADABLE
    source = data.get("source")
    return MaintenanceState(
        enabled_at=str(data.get("enabled_at") or ""),
        message=str(data.get("message") or ""),
        source="update" if source == "update" else "manual",
        by=str(data.get("by") or ""),
    )


def get(site: str) -> MaintenanceState | None:
    """The maintenance state of *site*, or ``None`` when the site is writable."""
    now = _monotonic()
    cached = _cache.get(site)
    if cached is not None and now - cached[0] < STAT_INTERVAL:
        return cached[2]
    file = path(site)
    try:
        mtime: int | None = file.stat().st_mtime_ns
    except FileNotFoundError:
        mtime = None
    except OSError as exc:
        # Not "no file": the flag can't be looked at - the careful side again.
        log.warning("maintenance.flag_unreadable", path=str(file), error=str(exc))
        state = _UNREADABLE
        _cache[site] = (now, -1, state)
        return state
    if cached is not None and cached[1] == mtime:
        state = cached[2]
    else:
        state = None if mtime is None else _read(file)
    _cache[site] = (now, mtime, state)
    return state


# The process's fallback site (``currentsite.txt`` - the task worker and the
# scheduler run without ``current_site``): (checked_at, site).
_fallback_site: tuple[float, str] | None = None


def context_site() -> str:
    """The context's site, else the process's active one (looked up at most
    once per :data:`STAT_INTERVAL`), else ``""``."""
    global _fallback_site
    site = current_site.get()
    if site:
        return site
    now = _monotonic()
    if _fallback_site is None or now - _fallback_site[0] >= STAT_INTERVAL:
        try:
            site = site_manager.get_active_site()
        except ValueError:
            site = ""
        _fallback_site = (now, site)
    return _fallback_site[1]


def is_active(site: str | None = None) -> bool:
    """Whether *site* (default: :func:`context_site`) is in maintenance mode."""
    site = site or context_site()
    if not site:
        return False
    return get(site) is not None


async def wait_until_off(site: str) -> None:
    """Return once *site* is out of maintenance (at once if it is not in it)."""
    while is_active(site):
        await asyncio.sleep(POLL_INTERVAL)


@contextmanager
def _locked(site: str) -> Generator[Path]:
    """Hold the site's flag lock (between processes: the CLI, ``grunt update``,
    Desk) - a change that depends on the current source reads it under it."""
    file = path(site)
    with open(file.with_name(f".{FILE_NAME}.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield file
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            _cache.pop(site, None)


def _current(file: Path) -> MaintenanceState | None:
    return _read(file) if file.exists() else None


def enable(site: str, message: str, source: str = "manual", by: str = "cli") -> MaintenanceState:
    """Turn the mode on for *site* (atomic write of the flag file).

    ``source="update"`` (``grunt update``) leaves a mode turned on by hand as
    it is - and returns that one: the update must not take it over and then
    turn it off.
    """
    state = MaintenanceState(
        enabled_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        message=message,
        source="update" if source == "update" else "manual",
        by=by,
    )
    with _locked(site) as file:
        current = _current(file)
        if state.source == "update" and current is not None and current.source == "manual":
            return current
        tmp = file.with_name(f".{FILE_NAME}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(asdict(state), ensure_ascii=False))
        os.replace(tmp, file)
    log.info("maintenance.enabled", site=site, source=state.source, by=by)
    return state


def disable(site: str, source: str | None = None) -> bool:
    """Turn the mode off for *site*; ``True`` when it was on (and, with
    *source*, turned on by that source - anything else stays)."""
    with _locked(site) as file:
        current = _current(file)
        if current is None or (source is not None and current.source != source):
            return False
        file.unlink(missing_ok=True)
    log.info("maintenance.disabled", site=site)
    return True


#: Requests that write while the mode is on: signing in and out (users must be
#: able to sign in and look at their data) and turning the mode off.
_WRITE_PATHS = re.compile(
    r"^/api/v1/(?:"
    r"method/grunt\.auth\.user_api\.(?:login_api|mfa_login_api|refresh_api|logout_api"
    r"|change_expired_password_api|mfa_enroll_begin|mfa_enroll_complete)"
    r"|method/grunt\.site\.maintenance_api\.set_mode"
    r"|auth/[^/]+/(?:begin|complete)"
    r"|oauth/[^/]+/callback"
    r")/?$"
)


def path_allows_writes(path: str) -> bool:
    """Whether a request to *path* may write while the mode is on."""
    return bool(_WRITE_PATHS.match(path))


_writes_allowed: ContextVar[bool] = ContextVar("maintenance_writes_allowed", default=False)


@contextmanager
def allow_writes() -> Generator[None]:
    """Let the code inside write while the mode is on (login, logout, …)."""
    token = _writes_allowed.set(True)
    try:
        yield
    finally:
        _writes_allowed.reset(token)


def writes_allowed() -> bool:
    return _writes_allowed.get()
