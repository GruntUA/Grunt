"""Retention - nightly deletion of documents older than their DocType allows.

``DocType.retention_days`` (+ optional ``retention_date_field``, default
``created_at``) sets the limit:

* ``is_log`` DocTypes (ErrorLog, ActivityLog, …) always have one - their own,
  else ``SystemSettings.log_retention_days``, else DEFAULT_LOG_RETENTION_DAYS -
  and are purged with one bulk DELETE (no hooks: they are append-only logs).
* Any other DocType opts in by setting ``retention_days``. Its documents are
  deleted one by one through the normal delete pipeline, so hooks run, child
  rows go with them and the trash keeps a restorable snapshot (unless the
  DocType turns ``track_deletions`` off). At most MAX_DELETES_PER_RUN per
  DocType per night, oldest first.
"""

from datetime import UTC, datetime, timedelta

from grunt.claims import prune as prune_claims
from grunt.db.api import GruntDB
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.site.manager import site_manager
from grunt.tasks.broker import retryable_task
lazy from grunt.document.api import documents
lazy from grunt.metadata.doctype import DocType
lazy from grunt.site.settings import get_setting

_db = GruntDB()  # stateless: reads through the context's session

DEFAULT_LOG_RETENTION_DAYS = 30
MAX_DELETES_PER_RUN = 1000


def _date_field(dt: DocType) -> str:
    return dt.retention_date_field or "created_at"


async def _purge_log(dt: DocType, cutoff: datetime) -> int:
    filters = {f"{_date_field(dt)}__lt": cutoff}
    children = {f.options for f in dt.fields if f.has_trait("table") and f.options}
    if children:
        names = await _db.get_all(dt.name, filters=filters, pluck="name", limit=None)
        for child in children if names else ():
            await _db.delete(child, {"parent_doctype": dt.name, "parent_name__in": names})
    return await _db.delete(dt.name, filters)


async def _purge_documents(dt: DocType, cutoff: datetime) -> int:
    field = _date_field(dt)
    names = await _db.get_all(
        dt.name,
        filters={f"{field}__lt": cutoff},
        pluck="name",
        order_by=field,
        order="asc",
        limit=MAX_DELETES_PER_RUN,
    )

    session = require_session()
    deleted = 0
    for name in names:
        try:
            async with session.begin_nested():  # a failed delete rolls back alone
                await documents.delete_doc(dt.name, name)
            deleted += 1
        except Exception as e:  # noqa: BLE001 - one undeletable doc must not stop the rest
            log.warning("retention.delete_failed", doctype=dt.name, name=name, error=str(e))
    return deleted


async def purge_doctype(dt: DocType, now: datetime, log_default: int) -> int:
    """Apply *dt*'s retention; returns how many documents were deleted."""
    if not dt.has_table or dt.is_child or dt.is_singleton:
        return 0
    days = dt.retention_days or (log_default if dt.is_log else None)
    if not days:
        return 0
    cutoff = now - timedelta(days=days)
    purge = _purge_log if dt.is_log else _purge_documents
    deleted = await purge(dt, cutoff)
    if deleted:
        log.info("retention.purged", doctype=dt.name, deleted=deleted, days=days)
    return deleted


@retryable_task()
async def purge_expired_documents() -> None:
    """Delete everything past its DocType's retention (see module doc)."""
    site = site_manager.get_active_site()
    maker = site_manager.get_session_maker(site)
    eng = site_manager.get_engine(site)
    now = datetime.now(UTC)

    async with maker() as session, system_context(session, eng):
        log_default = await get_setting("log_retention_days", DEFAULT_LOG_RETENTION_DAYS)

        total = 0
        for dt in await doctype_registry.list_all():
            try:
                total += await purge_doctype(dt, now, log_default)
                await session.commit()
            except Exception as e:
                await session.rollback()
                log.warning("retention.purge_failed", doctype=dt.name, error=str(e))

        try:
            pruned = await prune_claims(now)
            await session.commit()
        except Exception as e:
            await session.rollback()
            log.warning("retention.claims_failed", error=str(e))
        else:
            if pruned:
                log.info("retention.claims_pruned", deleted=pruned)

        log.info("retention.done", total_deleted=total)
