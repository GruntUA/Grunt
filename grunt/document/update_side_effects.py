"""Helpers for document update side effects.

Extracted from ``DocumentWriteMixin`` to keep write pipeline orchestration thin
while preserving existing behavior.
"""

import uuid
from datetime import UTC, datetime
from itertools import islice
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.document import pipeline
from grunt.document.registry import document_registry
from grunt.document.serde import audit_fields
from grunt.document.versioning import _SKIP_FIELDS, version_service, without_secrets
from grunt.i18n import _
from grunt.local import change_source
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.search.service import search_index_service
from grunt.store.sql import delete_child_rows

# SQLite allows at most 999 host parameters per statement (SQLITE_LIMIT_VARIABLE_NUMBER).
# We use 900 as a safe upper bound; PostgreSQL supports far more.
_IN_CHUNK = 900


async def record_update_changes(
    *,
    session: AsyncSession,
    engine: AsyncEngine,
    doctype_name: str,
    real_id: str,
    dt: Any,
    existing: dict[str, Any],
    result: dict[str, Any],
    user: str,
) -> None:
    """Create a version record and write an ActivityLog diff (best-effort).

    Fields marked ``no_history`` (values the system keeps up to date) are left
    out of both - a save that changed only them leaves no trace. A changed secret
    is an activity (who, when), its values are not kept.
    """
    quiet = {f.fieldname for f in dt.fields if f.no_history}
    diff_changes = [
        c for c in version_service._compute_diff(existing, result) if c["field"] not in quiet
    ]

    if dt.track_changes and diff_changes:
        try:
            await version_service.create_version(
                session=session,
                doctype=doctype_name,
                doc_id=real_id,
                old_doc=await without_secrets(dt, existing),
                new_doc=await without_secrets(dt, result),
                user=user,
                skip=quiet,
                keep=dt.max_versions,
                source=change_source(),
            )
        except Exception:
            log.exception("version.create_error", doctype=doctype_name, doc_id=real_id)

    if diff_changes:
        changed_fields = [
            item["field"] for item in diff_changes if item["field"] not in _SKIP_FIELDS
        ]
        await pipeline.changes_recorded(
            session=session,
            engine=engine,
            doctype=doctype_name,
            doc_id=real_id,
            dt=dt,
            changed_fields=changed_fields,
            user=user,
        )


async def fire_update_services(
    *,
    session: AsyncSession,
    doctype_name: str,
    dt: Any,
    result: dict[str, Any],
) -> None:
    """Update search index and fire outgoing webhooks after successful update."""
    await search_index_service.index_document(session, doctype_name, dt, result)
    await pipeline.after_write("after_update", session, doctype_name, result)


async def fire_delete_services(
    *,
    session: AsyncSession,
    doctype_name: str,
    real_id: str,
    existing: dict[str, Any],
) -> None:
    """Update external services after delete: search index and outgoing webhooks."""
    await search_index_service.remove_document(session, doctype_name, real_id)
    await pipeline.after_write("after_delete", session, doctype_name, existing)


async def run_bulk_delete_writes(
    *,
    session: AsyncSession,
    ml: Any,
    dt: Any,
    table: Any,
    doctype_name: str,
    final_ids: list[str],
) -> None:
    """Execute batched DELETE + child rows + MultiLink cleanup + search index cleanup.

    All IN-clause queries are chunked to stay within SQLite's 999-parameter limit.
    MultiLink and search-index helpers have their own internal chunking.
    """
    it = iter(final_ids)
    while chunk := list(islice(it, _IN_CHUNK)):
        await session.execute(table.delete().where(table.c.name.in_(chunk)))

    await delete_child_rows(session, dt, final_ids)
    await ml.delete_all_for_docs(doctype_name, final_ids)
    await session.flush()
    await search_index_service.remove_documents(session, doctype_name, final_ids)


async def bulk_delete_one_by_one(
    session: AsyncSession,
    engine: Any,
    doctype_name: str,
    ids: list[str],
    *,
    link_actions: dict[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Delete documents one at a time through the delete pipeline - for a
    controller without a table to batch the DELETE on - as the context's user.
    Aggregates errors."""

    deleted = 0
    errors: list[str] = []
    for doc_id in ids:
        try:
            controller = document_registry.get(doctype_name)
            doc = controller(doctype_name, {"name": doc_id}, session=session, engine=engine)
            doc._bind()
            async with session.begin_nested():
                await doc.delete(link_actions=link_actions)
            deleted += 1
        except Exception as e:
            errors.append(f"{doc_id}: {e}")
    return deleted, errors


async def write_bulk_delete_activity_log(
    *,
    session: AsyncSession,
    doctype_name: str,
    doc_ids: list[str],
    user: str,
    now: datetime | None = None,
) -> None:
    """Batch-insert ActivityLog rows for bulk deletion in a single SQL statement.

    This is a fast alternative to firing the ``after_delete`` hook N times.
    Each deleted document still gets its own audit row, so the trail is complete.
    """
    if not doc_ids:
        return

    _now = now or datetime.now(UTC)

    try:
        dt_log = await doctype_registry.get_meta("ActivityLog")
        if dt_log is None:
            raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": "ActivityLog"})
        t_log = dt_log.table

        table_cols = {c.name for c in t_log.c}

        def _make_row(doc_id: str) -> dict:
            raw = {
                "name": uuid.uuid4().hex[:10],
                "ref_doctype": doctype_name,
                "doc_id": doc_id,
                "user": user,
                "action": "Delete",
                "details": None,
                **audit_fields(user, _now),
            }
            return {k: v for k, v in raw.items() if k in table_cols}

        # Chunk INSERT to stay within SQLite's per-statement parameter limit.
        # Each ActivityLog row has ~10 columns; 900 // 10 = 90 rows per INSERT.
        insert_chunk = max(1, _IN_CHUNK // 10)
        it = iter(doc_ids)
        while chunk := list(islice(it, insert_chunk)):
            await session.execute(t_log.insert(), [_make_row(doc_id) for doc_id in chunk])

        await session.flush()
        log.info(
            "bulk_delete.activity_log_written",
            doctype=doctype_name,
            count=len(doc_ids),
        )
    except Exception:
        log.warning(
            "bulk_delete.activity_log_failed",
            doctype=doctype_name,
            count=len(doc_ids),
        )
