"""Backup tasks - run by the task worker."""

from datetime import UTC, datetime, timedelta
from typing import Any

from grunt.auth.language import language_of
from grunt.backups import (
    BackupBusyError,
    create_backup,
    list_backups,
    rotate,
)
from grunt.db.api import GruntDB
from grunt.db.dialects.archive import DEFAULT_COMPRESSION_LEVEL
from grunt.i18n import _, use_language
from grunt.local import system_context
from grunt.log import log
from grunt.monitoring.error_log import record_error as log_error
from grunt.progress import TaskCancelledError, track_progress
from grunt.site.manager import site_manager
from grunt.tasks.broker import task
lazy from grunt.storage.cloud.backups import upload_to_remotes

_db = GruntDB()  # stateless: reads through the context's session

# A backup counts as due a little early, so a job that fires on the hour
# doesn't skip a whole interval because the previous run took a minute.
_DUE_SLACK = timedelta(minutes=10)


async def _settings() -> dict:
    return {
        "enabled": bool(await _db.get_single_value("SystemSettings", "backup_enabled", True)),
        "interval": int(
            await _db.get_single_value("SystemSettings", "backup_interval_hours", 24) or 24
        ),
        "keep": int(await _db.get_single_value("SystemSettings", "backup_keep", 7) or 7),
        "with_files": bool(
            await _db.get_single_value("SystemSettings", "backup_include_files", True)
        ),
        "level": int(
            await _db.get_single_value(
                "SystemSettings", "backup_compression_level", DEFAULT_COMPRESSION_LEVEL
            )
            or DEFAULT_COMPRESSION_LEVEL
        ),
    }


async def _end_transaction(session) -> None:
    """Close the settings read before the minutes of disk I/O.

    The worker opens every SQLite transaction with ``BEGIN IMMEDIATE``
    (grunt/db/write_intent.py): left open, it would hold the database write
    lock for the whole backup and every save on the site would time out.
    """
    await session.rollback()


def is_due(site: str, interval_hours: int, now: datetime | None = None) -> bool:
    backups = list_backups(site)
    if not backups:
        return True
    now = now or datetime.now(UTC)
    return now - backups[0].created_at >= timedelta(hours=interval_hours) - _DUE_SLACK


async def _run(site: str, *, keep: int, **options: Any) -> str:
    progress = options.get("progress")
    try:
        backup = await create_backup(site, **options)
    except TaskCancelledError:
        log.info("backup.cancelled", site=site)
        raise
    except BackupBusyError:
        log.info("backup.busy", site=site)
        raise
    except Exception as exc:
        await log_error(exc=exc, title="Backup failed", context="Background Task")
        raise
    removed = rotate(site, keep)
    if removed:
        log.info("backup.rotated", site=site, removed=removed)
    # Copies in cloud storage (StorageRemote «Upload backups here»); a failing
    # remote is recorded there and never fails the backup itself.

    await upload_to_remotes(site, backup, progress)
    return backup.id


@task
async def scheduled_backup() -> str | None:
    """Hourly: make a backup if the configured interval has passed."""
    site = site_manager.get_active_site()
    maker = site_manager.get_session_maker(site)
    async with maker() as session, system_context(session, site_manager.get_engine(site)):
        cfg = await _settings()
        await _end_transaction(session)
        if not cfg["enabled"] or not is_due(site, cfg["interval"]):
            return None
        try:
            # No user to notify: the progress shows in «Active Background Tasks».
            result = None  # stays None when cancelled: track_progress swallows that
            async with track_progress(
                _("Backup"), user=None, unit="bytes", doctype="Backup", cancellable=True
            ) as progress:
                result = await _run(
                    site,
                    keep=cfg["keep"],
                    with_files=cfg["with_files"],
                    level=cfg["level"],
                    progress=progress,
                )
        except BackupBusyError:  # a job that waited in the queue while that one ran
            return None
        return result


@task
async def backup_now(
    with_database: bool = True,
    with_files: bool = True,
    with_config: bool = True,
    user: str | None = None,
) -> str:
    """Make a backup right away (the «Резервні копії» list button) of the chosen parts.

    *user* (who pressed the button) sees its progress in the task panel.
    """
    site = site_manager.get_active_site()
    maker = site_manager.get_session_maker(site)
    async with maker() as session, system_context(session, site_manager.get_engine(site)):
        cfg = await _settings()
        lang = await language_of(user)
        await _end_transaction(session)
        with use_language(lang):
            async with track_progress(
                _("Backup"), user=user, unit="bytes", doctype="Backup", cancellable=True
            ) as progress:
                return await _run(
                    site,
                    keep=cfg["keep"],
                    with_database=with_database,
                    with_files=with_files,
                    with_config=with_config,
                    level=cfg["level"],
                    progress=progress,
                )
