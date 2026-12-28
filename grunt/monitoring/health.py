"""System health - the checks behind the «Стан системи» report.

Every check returns rows ``{category, check, status, value, hint}`` with status
``OK`` / ``Warning`` / ``Error`` / ``Info``. A check that blows up becomes an
``Error`` row of its own - one broken subsystem never hides the others. The
browser half of the report (service worker, offline cache and queue) runs in
the page itself: ``frontend/src/core/browserHealth.ts``.
"""

import asyncio
import importlib.metadata
import json
import re
import shutil
import time
import tomllib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader
from packaging.version import InvalidVersion, Version
from sqlalchemy import func, inspect, literal_column, select, table, union_all

from grunt.api.context import whitelist
from grunt.api.v1.ws import manager
from grunt.apps.deps import app_packages
from grunt.apps.manifest import is_app
from grunt.auth.passwords import has_pepper
from grunt.backups import list_backups
from grunt.db.api import db
from grunt.db.dialects import dialect_for
from grunt.errors import throw
from grunt.i18n import N_, _
from grunt.i18n.jinja import install as install_i18n
from grunt.local import require_session, user_id
from grunt.log import log
from grunt.metadata.compiler import get_table_name
from grunt.metadata.registry import doctype_registry
from grunt.monitoring.rows import ERROR, INFO, OK, WARNING, Row, row
from grunt.site.env import ignored_site_settings, secret_key
from grunt.site.manager import current_site, site_manager
from grunt.tasks import scheduler as cron
from grunt.tasks.redis_introspect import DEAD_CONSUMER_IDLE_MS, redis_conn, s, stream_broker
from grunt.utils.redis import connect
from grunt.utils.sizes import human_size
from grunt.version import app_version, compatibility_error, framework_version
lazy from grunt.captcha.registry import captcha_registry
lazy from grunt.config import DEFAULT_SECRET_KEY, settings
lazy from grunt.db.alembic_utils import migration_state
lazy from grunt.document.api import documents
lazy from grunt.monitoring import updates
lazy from grunt.permissions.roles import role_holders
lazy from grunt.print.pdf import PdfEngineError, check_engine
lazy from grunt.storage.cloud import rclone
lazy from grunt.storage.cloud.files import cache_root

ERRORS_WARN_PER_DAY = 1
ERRORS_ERROR_PER_DAY = 100
STUCK_EMAIL_AFTER = timedelta(minutes=30)
DISK_WARN_FREE = 0.10
DISK_ERROR_FREE = 0.05
TOP_N = 10
COUNT_CHUNK = 200

_ROOT = Path(__file__).resolve().parents[2]  # apps/grunt
FRONTEND_DIST = _ROOT / "dist"
SERVICE_WORKER_SRC = _ROOT / "public" / "sw.js"


def _since(delta: timedelta) -> datetime:
    return datetime.now(UTC) - delta


def _session():

    return require_session()


# Database


async def check_database() -> list[Row]:
    session = _session()
    dialect = dialect_for(session.get_bind())
    started = time.perf_counter()
    version = await dialect.server_version(session)
    latency = (time.perf_counter() - started) * 1000
    rows = [
        row(
            _("Database"),
            _("Connection"),
            OK if latency < 200 else WARNING,
            f"{dialect.name} {version.split(' on ')[0]} · {latency:.0f} {_('ms')}",
            "" if latency < 200 else _("Slow database response."),
        )
    ]
    size = await dialect.database_size(session)
    if size is not None:
        rows.append(row(_("Database"), _("Size"), INFO, human_size(size)))
    return rows


async def largest_tables() -> list[Row]:
    """Top DocTypes by row count - what grows (logs usually) and may need retention."""
    session = _session()
    existing = await session.run_sync(lambda s: set(inspect(s.connection()).get_table_names()))
    tables = [
        (dt.name, table_name)
        for dt in await doctype_registry.list_all()
        if dt.has_table
        and not dt.is_singleton
        and (table_name := dt.table_name or get_table_name(dt.module, dt.name)) in existing
    ]
    # One UNION ALL per chunk instead of a count per DocType (SQLite caps a
    # compound SELECT at 500 terms).
    counts: list[tuple[str, int]] = []
    for start in range(0, len(tables), COUNT_CHUNK):
        chunk = tables[start : start + COUNT_CHUNK]
        stmt = union_all(
            *(
                select(literal_column(str(i)), func.count()).select_from(table(table_name))
                for i, (_name, table_name) in enumerate(chunk)
            )
        )
        for i, n in (await session.execute(stmt)).all():
            counts.append((chunk[i][0], n))
    counts.sort(key=lambda c: c[1], reverse=True)
    items = []
    for name, n in counts[:TOP_N]:
        dt = await doctype_registry.get_meta(name)
        retention = dt.retention_days if dt else None
        details = _("kept for %(days)s days") % {"days": retention} if retention else ""
        if dt and dt.is_log and not retention:
            details = _("log: general log retention period")
        items.append({"label": name, "count": n, "details": details})
    return items


# Background jobs & scheduler


async def check_background_jobs() -> list[Row]:
    cat = _("Background jobs")
    sb = stream_broker()
    if sb is None:
        return [
            row(
                cat,
                _("Job queue"),
                WARNING,
                _("in-process (no Redis)"),
                _(
                    "REDIS_URL is not set: jobs run inside the server process and are lost on "
                    "restart. Configure Redis and a worker for production."
                ),
            )
        ]
    async with redis_conn() as conn:
        assert conn is not None  # stream_broker() was checked above
        await conn.ping()
        consumers = await conn.xinfo_consumers(sb.queue_name, sb.consumer_group_name)
        groups = await conn.xinfo_groups(sb.queue_name)
    alive = [c for c in consumers if int(c.get("idle", 0)) < DEAD_CONSUMER_IDLE_MS]
    dead = len(consumers) - len(alive)
    rows = [row(cat, "Redis", OK, _("available"))]
    if not consumers:
        rows.append(
            row(
                cat,
                _("Workers"),
                ERROR,
                0,
                _("No worker is connected: background jobs are not running."),
            )
        )
    else:
        rows.append(
            row(
                cat,
                _("Workers"),
                OK if not dead else WARNING,
                _("%(count)s active") % {"count": len(alive)}
                + (", " + _("%(count)s idle") % {"count": dead} if dead else ""),
                _("A worker idle for over 10 min may have crashed; see Queue Workers.")
                if dead
                else "",
            )
        )
    group = next((g for g in groups if s(g.get("name")) == sb.consumer_group_name), None)
    if group is not None:
        lag = group.get("lag") or 0
        pending = group.get("pending") or 0
        rows.append(
            row(
                cat,
                _("Queue"),
                OK if lag < 100 else WARNING,
                _("%(queued)s queued, %(running)s running") % {"queued": lag, "running": pending},
                "" if lag < 100 else _("Jobs are piling up faster than they are processed."),
            )
        )
    return rows


async def check_scheduler() -> list[Row]:
    cat = _("Scheduler")
    if cron.is_leader:
        state = row(
            cat,
            _("Scheduler"),
            OK,
            _("running in this process, %(count)s jobs")
            % {"count": len(cron.scheduler.get_jobs())},
        )
    elif leader := await cron.current_leader():
        state = row(
            cat, _("Scheduler"), OK, _("running in process %(process)s") % {"process": leader}
        )
    else:
        state = row(
            cat,
            _("Scheduler"),
            ERROR,
            _("stopped"),
            _("Scheduled jobs (mailings, cleanup, digests) are not running."),
        )
    rows = [state]
    failed_jobs = cron.failed_jobs
    rows.append(
        row(
            cat,
            _("Unregistered jobs"),
            ERROR if failed_jobs else OK,
            len(failed_jobs),
            "; ".join(f"{p}: {e}" for p, e in failed_jobs.items())
            + " — "
            + _("fix the path in scheduler_events (hooks.py).")
            if failed_jobs
            else "",
        )
    )
    failed = await db.count(
        "ScheduledJobLog", {"status": "Failed", "started_at__gte": _since(timedelta(days=1))}
    )
    rows.append(
        row(
            cat,
            _("Failed runs in the last day"),
            OK if not failed else WARNING,
            failed,
            _("Details in the Scheduled Job Log.") if failed else "",
        )
    )
    return rows


# Errors, email


async def check_errors() -> list[Row]:
    n = await db.count("ErrorLog", {"created_at__gte": _since(timedelta(days=1))})
    status = OK if n < ERRORS_WARN_PER_DAY else WARNING if n < ERRORS_ERROR_PER_DAY else ERROR
    return [
        row(
            _("Errors"),
            _("Errors in the last day"),
            status,
            n,
            _("See the Error Log.") if n else "",
        )
    ]


async def top_errors() -> list[Row]:
    rows = await db.aggregate(
        "ErrorLog",
        filters={"created_at__gte": _since(timedelta(days=7))},
        group_by="title",
        aggregations={"count": "count(name)"},
        order_by="count",
        limit=TOP_N,
    )
    return [
        {"label": r["title"] or "—", "count": r["count"], "details": _("in 7 days")} for r in rows
    ]


async def check_email() -> list[Row]:
    cat = _("Email")
    outgoing = await db.count("EmailAccount", {"enable_outgoing": True})
    rows = [
        row(
            cat,
            _("Outgoing email account"),
            OK if outgoing else WARNING,
            outgoing,
            "" if outgoing else _("Emails (password reset, notifications) will not be sent."),
        )
    ]
    failed = await db.count(
        "EmailQueue", {"status": "Error", "created_at__gte": _since(timedelta(days=7))}
    )
    rows.append(row(cat, _("Sending errors in 7 days"), OK if not failed else WARNING, failed))
    stuck = await db.count(
        "EmailQueue",
        {"status__in": ["Pending", "Sending"], "created_at__lt": _since(STUCK_EMAIL_AFTER)},
    )
    rows.append(
        row(
            cat,
            _("Stuck emails"),
            OK if not stuck else WARNING,
            stuck,
            _("Emails have been waiting over 30 min; check the worker and SMTP.") if stuck else "",
        )
    )
    return rows


# Users & security


async def check_users() -> list[Row]:
    cat = _("Users and security")
    active = await db.count("User", {"is_active": True})
    sessions = await db.count("UserSession", {"is_active": True})
    managers = [h["user"] for h in await role_holders(["System Manager"])]
    without_mfa = await db.get_all(
        "User",
        filters={"name__in": managers or [""], "is_active": True, "mfa_enabled": False},
        pluck="name",
    )
    locked = await db.count("User", {"locked_until__gt": datetime.now(UTC)})
    return [
        row(cat, _("Active users"), INFO, active),
        row(cat, _("Active sessions"), INFO, sessions),
        row(
            cat,
            _("Administrators without 2FA"),
            OK if not without_mfa else WARNING,
            len(without_mfa),
            ", ".join(without_mfa[:5]) if without_mfa else "",
        ),
        row(cat, _("Locked accounts"), OK if not locked else WARNING, locked),
        await _api_keys_row(cat),
    ]


async def _api_keys_row(cat: str) -> Row:
    """Active API keys still in the pre-scrypt format - its own row, so a
    failing scan doesn't hide the rest of the section."""
    try:
        legacy = await legacy_api_keys()
    except Exception as e:  # a broken scan is a finding, not a crash
        return row(cat, _("API keys in the old format"), ERROR, "—", str(e))
    hint = (
        _("These keys no longer work: reissue the ones still needed, deactivate the rest: %(keys)s")
        % {"keys": ", ".join(legacy[:5])}
        if legacy
        else ""
    )
    return row(
        cat, _("API keys in the old format"), OK if not legacy else WARNING, len(legacy), hint
    )


async def legacy_api_keys() -> list[str]:
    """Labels of active API keys still stored as a bare SHA-256 - from before
    scrypt (PERMISSIONS_PLAN step 7c). They no longer authenticate: release
    v0.11.0 rehashed a key on its first use, so one still listed was never used
    since - reissue it or deactivate it."""
    rows = await db.get_all(
        "ApiKey",
        filters={"is_active": True},
        fields=["label", "key_prefix", "key_hash"],
        limit=None,
    )
    return [
        f"{r.label or '?'} ({r.key_prefix})"
        for r in rows
        if not str(r.key_hash or "").startswith("scrypt$")
    ]


async def check_config() -> list[Row]:

    cat = _("Configuration")
    return [
        row(
            cat,
            _("Debug mode"),
            WARNING if settings.debug else OK,
            _("enabled") if settings.debug else _("disabled"),
            _("DEBUG=true in production exposes extra error details.") if settings.debug else "",
        ),
        row(
            cat,
            _("Secret key"),
            ERROR if secret_key() == DEFAULT_SECRET_KEY else OK,
            _("default") if secret_key() == DEFAULT_SECRET_KEY else _("custom"),
            _("Set SECRET_KEY in the site's .env: with the default key, tokens can be forged.")
            if secret_key() == DEFAULT_SECRET_KEY
            else "",
        ),
        _pepper_row(cat),
        _ignored_settings_row(cat),
        *_env_mode_row(cat),
        *_captcha_rows(cat),
    ]


def _captcha_rows(cat: str) -> list[Row]:
    """An app that brings CAPTCHA but will not load: its places are refusing."""
    try:
        captcha_registry.policy()
    except RuntimeError as e:
        return [row(cat, _("CAPTCHA"), ERROR, _("check failed"), str(e))]
    return []


def _pepper_row(cat: str) -> Row:
    try:
        peppered = has_pepper()
    except (OSError, ValueError) as e:
        return row(
            cat,
            _("Password pepper"),
            ERROR,
            _("unreadable"),
            _("The site's .env cannot be read: %(error)s") % {"error": e},
        )
    return row(
        cat,
        _("Password pepper"),
        OK if peppered else WARNING,
        _("set") if peppered else _("not set"),
        ""
        if peppered
        else _(
            "Add PASSWORD_PEPPER to the site's .env and restart: without it a leaked "
            "database is enough to guess passwords. Keep it with the backups - "
            "losing it means resetting every password."
        ),
    )


def _env_mode_row(cat: str) -> list[Row]:
    """A site .env others may read gives away its signing key and pepper."""
    try:
        env = site_manager.sites_dir / site_manager.get_active_site() / ".env"
        mode = env.stat().st_mode
    except OSError, ValueError:
        return []
    if not mode & 0o077:
        return []
    return [
        row(
            cat,
            _("Site .env permissions"),
            WARNING,
            oct(mode & 0o777)[2:],
            _(
                "Other users of the server can read the site's .env (its SECRET_KEY and "
                "PASSWORD_PEPPER): run chmod 600 on it."
            ),
        )
    ]


def _ignored_settings_row(cat: str) -> Row:
    """The site's .env keys this process never read - only DATABASE_URL,
    SECRET_KEY and PASSWORD_PEPPER are per site (``grunt.site.env``)."""
    try:
        ignored = ignored_site_settings(site_manager.get_active_site())
    except ValueError:
        ignored = []
    return row(
        cat,
        _("Site .env"),
        WARNING if ignored else OK,
        ", ".join(ignored) if ignored else _("in use"),
        _(
            "The server does not use these values of the site's .env - they apply to "
            "every site of the process: set them in its environment (the .env it starts with)."
        )
        if ignored
        else "",
    )


# Storage


async def check_storage() -> list[Row]:
    cat = _("Files")
    count = await db.count("File")
    [agg] = await db.aggregate("File", aggregations={"size": "sum(file_size)"})
    rows = [row(cat, _("Files"), INFO, f"{count} · {human_size(agg.get('size') or 0)}")]
    site_dir = site_manager.sites_dir / site_manager.get_active_site()
    usage = shutil.disk_usage(site_dir)
    free = usage.free / usage.total
    status = OK if free >= DISK_WARN_FREE else WARNING if free >= DISK_ERROR_FREE else ERROR
    rows.append(
        row(
            cat,
            _("Free disk space"),
            status,
            _("%(free)s of %(total)s")
            % {"free": human_size(usage.free), "total": human_size(usage.total)}
            + f" ({free:.0%})",
            "" if status == OK else _("Free up space: uploads and the database may stop working."),
        )
    )
    return rows


# Realtime (WebSocket)

WS_ECHO_EVENT = "health_echo"
REDIS_ROUNDTRIP_TIMEOUT = 2.0


async def check_realtime() -> list[Row]:
    """Connections of this process + the Redis pub/sub relay that carries
    realtime messages between processes (web workers, the task worker)."""

    cat = _("WebSockets")
    channels = manager._connections
    users = {c for c, conns in channels.items() if c.startswith("user:") and conns}
    rows = [
        row(
            cat,
            _("Connections (this process)"),
            INFO,
            _("%(connections)s connections, %(users)s users")
            % {"connections": manager._total_connections(), "users": len(users)},
        )
    ]
    if not settings.redis_url:
        rows.append(
            row(
                cat,
                _("Cross-process relay"),
                INFO,
                _("no Redis"),
                _(
                    "Messages reach only this process's clients, which is enough for a single "
                    "server process without a separate worker."
                ),
            )
        )
        return rows

    key = f"grunt:ws:__health__:{uuid.uuid4().hex}"
    r = connect(socket_connect_timeout=1)
    try:
        pubsub = r.pubsub()
        await pubsub.subscribe(key)
        started = time.perf_counter()
        await r.publish(key, "ping")
        got = None
        deadline = started + REDIS_ROUNDTRIP_TIMEOUT
        while got is None and time.perf_counter() < deadline:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.2)
            if msg and msg.get("type") == "message":
                got = time.perf_counter() - started
            await asyncio.sleep(0)
        await pubsub.unsubscribe(key)
        await pubsub.aclose()
    finally:
        await r.aclose()
    rows.append(
        row(cat, _("Redis relay"), OK, f"{_('working')}, {got * 1000:.0f} {_('ms')}")
        if got is not None
        else row(
            cat,
            _("Redis relay"),
            ERROR,
            _("not working"),
            _(
                "Messages from the worker and other processes (import progress, notifications) "
                "will not reach the browser."
            ),
        )
    )
    listening = manager.redis_listener_alive or not channels
    rows.append(
        row(
            cat,
            _("Redis listener in this process"),
            OK if listening else WARNING,
            _("working") if manager.redis_listener_alive else _("not working"),
            ""
            if listening
            else _(
                "There are connections but the listener is down: Redis messages are not delivered."
            ),
        )
    )
    return rows


@whitelist(method="POST", perm="grunt.system_monitor")
async def ws_echo(nonce: str) -> dict[str, Any]:
    """Push a test event to the caller's own user channel - the browser half
    of the report checks it arrives exactly once (grunt/api/v1/ws.py)."""
    await manager.send_to_user(user_id(), {"event": WS_ECHO_EVENT, "data": {"nonce": nonce}})
    return {"sent": True}


# Backups


async def check_backups() -> list[Row]:
    cat = _("Backups")
    site = site_manager.get_active_site()
    backups = list_backups(site)
    enabled = bool(await db.get_single_value("SystemSettings", "backup_enabled", True))
    interval = int(await db.get_single_value("SystemSettings", "backup_interval_hours", 24) or 24)
    rows = []
    if not enabled:
        rows.append(
            row(
                cat,
                _("Schedule"),
                WARNING,
                _("disabled"),
                _("Enable it in System Settings → Backups."),
            )
        )
    if not backups:
        rows.append(
            row(
                cat,
                _("Latest backup"),
                ERROR,
                _("none"),
                _("Click Create now in Backups, or run `grunt db backup`."),
            )
        )
        return rows
    last = backups[0]
    age = datetime.now(UTC) - last.created_at
    hours = age.total_seconds() / 3600
    # One missed run is a warning, two an error (the worker or scheduler is down).
    status = OK if hours < interval + 2 else WARNING if hours < 2 * interval + 2 else ERROR
    rows.append(
        row(
            cat,
            _("Latest backup"),
            status,
            _("%(hours)s h ago") % {"hours": f"{hours:.0f}"} + f" · {human_size(last.size())}",
            ""
            if status == OK
            else _(
                "Backups are not being created on schedule; check the worker and the error log."
            ),
        )
    )
    if "database" not in last.files:
        rows.append(row(cat, _("Database in the latest backup"), ERROR, _("missing")))
    rows.append(
        row(
            cat,
            _("Backups kept"),
            INFO,
            f"{len(backups)} · {human_size(sum(b.size() for b in backups))}",
        )
    )
    return rows


# Cloud storage


async def check_cloud() -> list[Row]:

    cat = _("Cloud storage")
    remotes = await db.get_all("StorageRemote", filters={"enabled": True}, fields=["*"], limit=None)
    if not remotes:
        return [row(cat, _("Storages"), INFO, _("none"), _("Backups stay on this server only."))]
    rows = []
    if not rclone.is_installed():
        rows.append(
            row(
                cat,
                "rclone",
                WARNING,
                _("not installed"),
                _("It will be downloaded automatically on first use."),
            )
        )
    interval = int(await db.get_single_value("SystemSettings", "backup_interval_hours", 24) or 24)
    for remote in remotes:
        title = remote.title or remote.name
        if remote.last_status == "Error":
            rows.append(row(cat, title, ERROR, _("error"), remote.last_error or ""))
        elif remote.last_status == "OK":
            rows.append(row(cat, title, OK, remote.quota or _("works")))
        else:
            rows.append(
                row(
                    cat,
                    title,
                    WARNING,
                    _("not checked"),
                    _("Click Test connection in the storage."),
                )
            )
        if remote.use_for_backups:
            last = remote.last_backup_at
            hours = (datetime.now(UTC) - last).total_seconds() / 3600 if last else None
            status = (
                ERROR
                if hours is None or hours >= 2 * interval + 2
                else WARNING
                if hours >= interval + 2
                else OK
            )
            rows.append(
                row(
                    cat,
                    _("Latest backup in “%(name)s”") % {"name": title},
                    status,
                    _("none")
                    if hours is None
                    else _("%(hours)s h ago") % {"hours": f"{hours:.0f}"},
                    ""
                    if status == OK
                    else _("Backups are not reaching this storage; see its status."),
                )
            )
        if remote.use_for_files:
            rows.append(
                row(
                    cat,
                    _("Files in “%(name)s”") % {"name": title},
                    INFO,
                    f"{remote.offloaded_files or 0} · {remote.offloaded_size or '0'}",
                )
            )
            cache = cache_root()
            size = sum(p.stat().st_size for p in cache.glob("*/*/*")) if cache.is_dir() else 0
            rows.append(row(cat, _("Local cache of cloud files"), INFO, human_size(size)))
    return rows


# Apps' Python dependencies


def _requirement_name(spec: str) -> str:
    return re.split(r"[\s\[<>=!~;@]", spec.strip(), maxsplit=1)[0]


async def check_app_dependencies() -> list[Row]:
    """Every package an app declares in its pyproject.toml is installed."""
    missing: list[str] = []
    apps = app_packages(site_manager.bench_dir / "apps")
    for app in apps:
        project = tomllib.loads((app / "pyproject.toml").read_text()).get("project", {})
        for spec in [app.name, *project.get("dependencies", [])]:
            name = _requirement_name(spec)
            try:
                importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                missing.append(f"{app.name}: {name}")
    return [
        row(
            _("App dependencies"),
            _("Apps' Python packages"),
            ERROR if missing else OK,
            _("%(count)s missing") % {"count": len(missing)}
            if missing
            else _("%(count)s apps, all installed") % {"count": len(apps)},
            (_("Run `grunt app deps`. Missing:") + " " + ", ".join(missing)) if missing else "",
        ),
        stray_venvs_row(site_manager.bench_dir / "apps"),
    ]


def stray_venvs_row(apps_dir: Path) -> Row:
    """Apps run from the framework's venv; a .venv inside an app (left by
    `uv run` in its folder) gets picked up by editors and shells instead."""
    stray = sorted(
        d.name
        for d in (apps_dir.iterdir() if apps_dir.is_dir() else [])
        if d.name != "grunt" and (d / ".venv" / "pyvenv.cfg").exists()
    )
    return row(
        _("App dependencies"),
        _("Separate app environments"),
        WARNING if stray else OK,
        ", ".join(stray) if stray else _("none"),
        _(
            "Apps use apps/grunt/.venv. Delete: %(paths)s and add "
            "[tool.uv] managed = false to their pyproject.toml"
        )
        % {"paths": " ".join(f"apps/{name}/.venv" for name in stray)}
        if stray
        else "",
    )


# PDF


async def check_pdf() -> list[Row]:
    """Chromium for print-to-PDF launches. A new Playwright release wants a
    new Chromium build, which `grunt update` installs."""
    check = _("Chromium (Playwright)")
    try:
        version = await check_engine()
    except PdfEngineError:
        return [
            row(
                _("PDF"),
                check,
                ERROR,
                _("not installed"),
                _(
                    "Printing to PDF and signing print formats do not work. Run `grunt update` "
                    "or `.venv/bin/python -m playwright install --only-shell chromium` in "
                    "apps/grunt; on a new server also `playwright install-deps chromium` as root."
                ),
            )
        ]
    return [row(_("PDF"), check, OK, f"Playwright {version}")]


# Versions


def _commit(version: str) -> str:
    """The version without the ``.dYYYYMMDD`` mark of uncommitted changes:
    an edited working tree is not a different release, and the date in that
    mark changes daily on its own."""
    return re.sub(r"\.d\d{8}$", "", version)


def _older(code: str, db: str) -> bool:
    """Whether the running code predates the version the database was
    migrated with - the server was started before a newer checkout ran
    `grunt migrate`, so migrating again changes nothing; a restart does."""
    try:
        return Version(code) < Version(db)
    except InvalidVersion:
        return False


async def check_versions() -> list[Row]:
    """Framework and app versions (git tags) next to the versions this site's
    database was last migrated with and the newest release (one row per app),
    the Alembic migration state, and apps whose ``required_grunt`` the running
    framework does not satisfy - those are not loaded."""
    cat = _("Framework and apps")
    # code_rows() asks the network and never the database - safe next to the session.
    rows, available = await asyncio.gather(_version_rows(cat), updates.code_rows(cat))
    return _merge_by_check(rows, available)


async def _version_rows(cat: str) -> list[Row]:
    migrated = {
        r["name"]: r.get("version") or ""
        for r in await documents.get_list("GruntInstalledApp", fields=["name", "version"])
    }

    def version_row(name: str, code: str, problem: str | None = None) -> Row:
        if problem:
            return row(cat, name, ERROR, code, _("Not loaded: %(reason)s") % {"reason": problem})
        db = _commit(migrated.get(name) or "")
        if db == _commit(code):
            db = ""
        if db and _older(_commit(code), db):
            return row(
                cat,
                name,
                WARNING,
                code,
                _("The database was migrated with newer code (%(version)s). Restart the server.")
                % {"version": db},
            )
        if db:
            return row(
                cat,
                name,
                WARNING,
                code,
                _("The database was migrated with %(version)s. Run `grunt migrate`.")
                % {"version": db},
            )
        return row(cat, name, INFO, code)

    rows = [version_row("grunt", framework_version())]
    apps_dir = site_manager.bench_dir / "apps"
    for app_dir in sorted(apps_dir.iterdir() if apps_dir.is_dir() else []):
        if app_dir.name == "grunt" or not is_app(app_dir):
            continue
        rows.append(version_row(app_dir.name, app_version(app_dir), compatibility_error(app_dir)))
    rows.append(await _migrations_row(cat))
    return rows


_RANK = {INFO: 0, OK: 1, WARNING: 2, ERROR: 3}


def _merge_by_check(rows: list[Row], extra: list[Row]) -> list[Row]:
    """``rows`` with the ``extra`` row of the same check folded in (the worse
    status, the extra's value, both hints), then the rest of ``extra``."""
    by_check = {r["check"]: r for r in extra}
    merged = []
    for r in rows:
        if (other := by_check.pop(r["check"], None)) is None:
            merged.append(r)
            continue
        status = max(r["status"], other["status"], key=lambda s: _RANK.get(s, 0))
        hint = " ".join(h for h in (r["hint"], other["hint"]) if h)
        merged.append({**r, "status": status, "value": other["value"] or r["value"], "hint": hint})
    return merged + [r for r in extra if r["check"] in by_check]


async def _migrations_row(cat: str) -> Row:

    state = await asyncio.to_thread(
        migration_state, site_manager.get_database_url(current_site.get())
    )
    check = _("Database migrations")
    if not state.known:
        return row(
            cat,
            check,
            ERROR,
            str(state.current),
            _("The database was migrated by a newer release than the running code."),
        )
    if state.current == state.head:
        return row(cat, check, OK, state.current or "-")
    return row(
        cat,
        check,
        WARNING,
        f"{state.current or '-'} → {state.head}",
        _("Pending migrations. Run `grunt migrate`."),
    )


# Offline mode (server side)


async def check_offline_build() -> list[Row]:
    """The service worker exists only in the production build - check it is there."""
    cat = _("Offline mode")
    manifest = FRONTEND_DIST / "precache-manifest.json"
    if not manifest.exists():
        return [
            row(
                cat,
                _("Production build"),
                WARNING,
                _("missing"),
                _(
                    "No dist/precache-manifest.json: offline mode works only with a production "
                    "build (`npm run build`). In development (Vite dev) the service worker is "
                    "not registered."
                ),
            )
        ]
    files = json.loads(manifest.read_text())
    built = datetime.fromtimestamp(manifest.stat().st_mtime, UTC)
    rows = [
        row(
            cat,
            _("Production build"),
            OK,
            _("%(count)s files") % {"count": len(files)} + f", {built:%d.%m.%Y %H:%M} UTC",
        )
    ]
    dist_sw = FRONTEND_DIST / "sw.js"
    if not dist_sw.exists():
        rows.append(row(cat, _("Service worker in the build"), ERROR, _("missing")))
    elif SERVICE_WORKER_SRC.exists() and dist_sw.read_bytes() != SERVICE_WORKER_SRC.read_bytes():
        rows.append(
            row(
                cat,
                _("Service worker in the build"),
                WARNING,
                _("outdated"),
                _("public/sw.js changed after the build; rebuild the frontend."),
            )
        )
    else:
        rows.append(row(cat, _("Service worker in the build"), OK, _("up to date")))
    return rows


# Updates (grunt.monitoring.updates - it imports the row helpers from here, so
# it is reached only when a check runs)


async def check_runtimes() -> list[Row]:
    return await updates.check_runtimes()


async def check_tools() -> list[Row]:
    return await updates.check_tools()


async def check_packages() -> list[Row]:
    return await updates.check_packages()


# Runner

CHECKS: list[tuple[str, Callable[[], Awaitable[list[Row]]]]] = [
    (N_("Database"), check_database),
    (N_("Background jobs"), check_background_jobs),
    (N_("Scheduler"), check_scheduler),
    (N_("Errors"), check_errors),
    (N_("Email"), check_email),
    (N_("Users and security"), check_users),
    (N_("Configuration"), check_config),
    (N_("Files"), check_storage),
    (N_("Backups"), check_backups),
    (N_("Cloud storage"), check_cloud),
    (N_("WebSockets"), check_realtime),
    (N_("App dependencies"), check_app_dependencies),
    (N_("PDF"), check_pdf),
    (N_("Framework and apps"), check_versions),
    (N_("Runtimes"), check_runtimes),
    (N_("Tools"), check_tools),
    (N_("Packages"), check_packages),
    (N_("Offline mode"), check_offline_build),
]


async def _safe(category: str, fn: Callable[[], Awaitable[Any]]) -> Any:
    try:
        # Savepoint: on PostgreSQL a failed query would poison the whole transaction.
        async with _session().begin_nested():
            return await fn()
    except Exception as e:  # a broken subsystem is a finding, not a crash
        log.warning("health.check_failed", check=fn.__name__, error=str(e))
        return [
            row(_(category), fn.__name__.removeprefix("check_"), ERROR, _("check failed"), str(e))
        ]


async def _items(fn: Callable[[], Awaitable[list[Row]]]) -> list[Row]:
    try:
        return await fn()
    except Exception as e:  # the check rows already cover the subsystem
        log.warning("health.items_failed", source=fn.__name__, error=str(e))
        return []


# Report page - SystemHealthReport opens on a skeleton (sections()), then the
# page asks for every section in parallel (run_section): one request each, so
# each on its own DB session, and a slow one (the update checks ask the
# network) holds up only its own rows.

ITEMS: list[tuple[str, Callable[[], Awaitable[list[Row]]]]] = [
    (N_("Most frequent errors (7 days)"), top_errors),
    (N_("Largest tables"), largest_tables),
]
_CHECKS = {fn.__name__.removeprefix("check_"): (category, fn) for category, fn in CHECKS}
_ITEMS = {fn.__name__: (label, fn) for label, fn in ITEMS}

STATUS_LABELS = {OK: N_("Good"), WARNING: N_("Warning"), ERROR: N_("Problem"), INFO: N_("Info")}
STATUS_COLORS = {
    OK: "var(--success)",
    WARNING: "var(--warning)",
    ERROR: "var(--destructive)",
    INFO: "var(--muted-foreground)",
}

_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    trim_blocks=True,
)
install_i18n(_templates)
_templates.globals.update(STATUS_LABELS=STATUS_LABELS, STATUS_COLORS=STATUS_COLORS)


def render(kind: str, **context: Any) -> str:
    return _templates.get_template("system_health.html").render(kind=kind, **context)


def _groups(rows: list[Row]) -> list[tuple[str, list[Row]]]:
    """Rows by category, in the order the categories first appear."""
    groups: dict[str, list[Row]] = {}
    for r in rows:
        groups.setdefault(str(r.get("category") or ""), []).append(r)
    return list(groups.items())


def sections() -> list[dict[str, str]]:
    return [
        {"key": key, "label": _(category), "kind": "checks"}
        for key, (category, _fn) in _CHECKS.items()
    ] + [{"key": key, "label": _(label), "kind": "items"} for key, (label, _fn) in _ITEMS.items()]


def skeleton() -> dict[str, Any]:
    """The report before any check ran - every section shown as pending."""
    checks = [s for s in sections() if s["kind"] == "checks"]
    return {
        "checked_at": datetime.now(UTC),
        "sections": sections(),
        "report": render("report", sections=checks),
        **{key: render("items", key=key, pending=True) for key in _ITEMS},
        "browser_report": render("checks", groups=[]),
    }


@whitelist(method="GET", perm="grunt.system_monitor")
async def run_section(key: str) -> dict[str, Any]:
    """One section of the report: its rows and their markup."""
    if key in _CHECKS:
        category, fn = _CHECKS[key]
        rows = await _safe(category, fn)
        return {"key": key, "rows": rows, "html": render("section", key=key, groups=_groups(rows))}
    if key in _ITEMS:
        rows = await _items(_ITEMS[key][1])
        return {"key": key, "rows": rows, "html": render("items", key=key, rows=rows)}
    throw(_("Unknown section of the report: %(key)s") % {"key": key}, code="NOT_FOUND")


@whitelist(method="POST", perm="grunt.system_monitor")
async def render_checks(rows: list[dict[str, Any]]) -> str:
    """Markup for the browser's own checks (frontend/src/core/browserHealth.ts) -
    the same table as the server sections."""
    return render("checks", groups=_groups(rows))
