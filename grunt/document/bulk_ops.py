"""Bulk document operations shared by API handlers."""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import delete as sa_delete
from sqlalchemy.engine import CursorResult

from grunt.api.v1.ws import manager
from grunt.auth.current import user_context
from grunt.db.session import async_session_factory
from grunt.i18n import _
from grunt.log import log
from grunt.metadata.compiler import MULTI_LINK_TABLE
from grunt.metadata.registry import doctype_registry
from grunt.permissions.perms import has_perm
from grunt.query.parse import as_list
from grunt.search.service import _search_index_table
from grunt.store.sql import delete_child_rows
lazy from grunt.document.api import documents
lazy from grunt.document.on_delete import rules_for

ProgressCallback = Callable[[int, int, int], Awaitable[None]]


# Records per loop iteration when deleting all matching docs.
# Small enough to avoid huge IN() queries; large enough to be efficient.
_DELETE_ALL_BATCH = 5_000


class BulkDeleteTask:
    """Background task that deletes many documents and streams progress.

    Three independent strategies, each with different guarantees - pick by
    what the caller actually needs, not by which one runs first in this file:

    +---------------------+------------------+----------+-------------------------+
    | Method               | Input            | Hooks?   | Cost                   |
    +---------------------+------------------+----------+-------------------------+
    | run()                | explicit id list | yes      | one delete per id       |
    | run_delete_all()     | filters/search   | yes      | batched, iterative      |
    | run_fast_delete_all()| filters/search   | **no**   | raw SQL, System Manager only|
    +---------------------+------------------+----------+-------------------------+

    ``run_fast_delete_all`` is the only one that bypasses the document
    lifecycle entirely (no before_delete/after_delete, no notification or
    assignment rule evaluation, no per-row ActivityLog) - it exists purely
    for "empty this huge table" administration, not everyday bulk actions.
    """

    def __init__(self) -> None:
        self._manager = manager

    # Delete explicit list of IDs

    async def run(
        self,
        doctype: str,
        ids: Sequence[str],
        *,
        user: str,
        engine: Any,
        replace_with: str | None = None,
        link_actions: dict[str, str] | None = None,
    ) -> None:
        """Delete document IDs and send progress/done events to one user."""
        total = len(ids)
        progress_cb = self._make_progress_cb(user, total)

        try:
            async with async_session_factory() as session, user_context(session, engine, user):
                deleted, errors = await documents.bulk_delete_docs(
                    doctype,
                    list(ids),
                    replace_with=replace_with,
                    link_actions=link_actions,
                    progress_cb=progress_cb,
                )

            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    "data": {"deleted": deleted, "total": total, "errors": errors},
                },
            )
        except Exception as e:
            log.exception("bulk_delete.failed", doctype=doctype, error=str(e))
            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    # Nothing is committed: the batch rolled back.
                    "data": {
                        "deleted": 0,
                        "total": total,
                        "errors": [str(getattr(e, "detail", e))],
                    },
                },
            )

    # Delete all matching filters in a loop

    async def run_delete_all(
        self,
        doctype: str,
        *,
        filters: dict[str, Any] | None,
        search: str | None,
        user: str,
        engine: Any,
        batch_size: int = _DELETE_ALL_BATCH,
    ) -> None:
        """Delete ALL documents matching *filters* in rolling batches.

        Unlike ``run()``, this method does not pre-fetch all IDs.
        Each iteration fetches the next ``batch_size`` surviving records and
        deletes them, until no records remain.  Progress is streamed via
        WebSocket after every batch.
        """
        total_deleted = 0
        all_errors: list[str] = []

        # One-time count for accurate progress display.
        try:
            async with async_session_factory() as session, user_context(session, engine, user):
                grand_total: int = await documents.count(doctype, filters=filters)  # type: ignore[arg-type]
        except Exception:
            grand_total = 0

        log.info(
            "bulk_delete_all.started",
            doctype=doctype,
            grand_total=grand_total,
            batch_size=batch_size,
        )

        # Documents a check refused stay in the table - the next batch skips them.
        refused: set[str] = set()
        try:
            while True:
                # Fetch the next batch of IDs that still exist.
                batch_filters: dict[str, Any] = dict(filters or {})
                if refused:
                    batch_filters["name__nin"] = sorted(
                        refused | set(as_list(batch_filters.get("name__nin", [])))
                    )
                async with (
                    async_session_factory() as session,
                    user_context(session, engine, user),
                ):
                    rows = await documents.get_list(
                        doctype,
                        filters=batch_filters,
                        search=search,
                        fields=["name"],
                        limit=batch_size,
                        page=1,
                    )

                if not rows:
                    break  # nothing left

                ids = [str(r["name"]) for r in rows]

                # Delete the batch.
                async with (
                    async_session_factory() as session,
                    user_context(session, engine, user),
                ):
                    deleted, errors = await documents.bulk_delete_docs(doctype, ids)

                total_deleted += deleted
                all_errors.extend(errors)
                before = len(refused)
                refused.update(i for i in ids if any(e.startswith(f"{i}: ") for e in errors))

                # Stream progress to the requesting user.
                await self._manager.send_to_user(
                    user,
                    {
                        "event": "bulk_delete_progress",
                        "data": {
                            "done": total_deleted,
                            "total": grand_total,
                            "errors": len(all_errors),
                        },
                    },
                )

                log.info(
                    "bulk_delete_all.batch",
                    doctype=doctype,
                    batch=len(ids),
                    total_deleted=total_deleted,
                    grand_total=grand_total,
                )

                if deleted == 0 and len(refused) == before:
                    # No progress made and nothing new to skip - stop rather
                    # than fetch the same batch again.
                    log.warning(
                        "bulk_delete_all.no_progress",
                        doctype=doctype,
                        batch_errors=len(errors),
                    )
                    break

                if len(rows) < batch_size:
                    # Last batch was smaller than requested -> we're done.
                    break

            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    "data": {
                        "deleted": total_deleted,
                        "total": grand_total,
                        "errors": all_errors,
                    },
                },
            )
            log.info(
                "bulk_delete_all.done",
                doctype=doctype,
                total_deleted=total_deleted,
                errors=len(all_errors),
            )

        except Exception as e:
            log.exception("bulk_delete_all.failed", doctype=doctype, error=str(e))
            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    "data": {
                        "deleted": total_deleted,
                        "total": grand_total,
                        "errors": all_errors + [str(e)],
                    },
                },
            )

    # Fast truncate (System Manager only, no hooks)

    async def run_fast_delete_all(
        self,
        doctype: str,
        *,
        filters: dict[str, Any] | None,
        search: str | None = None,
        user: str,
        engine: Any,
        batch_size: int = _DELETE_ALL_BATCH,
    ) -> None:
        """Delete records directly via SQL - no lifecycle hooks, no per-row overhead.

        ~100× faster than ``run_delete_all()`` for large datasets.
        Only System Manager may call this method.

        The rows are exactly what the list shows for *filters*/*search*
        (``grunt.get_list``: permissions, child_of, search fields), taken in
        batches of *batch_size*; for each batch:
        1. DELETE FROM <doctype table> WHERE name IN (batch)
        2. DELETE their MultiLinks and search-index entries
        Then one summary ActivityLog entry.
        """

        if not await has_perm("grunt.bulk_delete", user=user):
            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    "data": {
                        "deleted": 0,
                        "total": 0,
                        "errors": [_("Only a superadmin can run a fast delete")],
                    },
                },
            )
            return

        try:
            async with async_session_factory() as session, user_context(session, engine, user):
                dt = await doctype_registry.get_meta(doctype)
                if dt is None:
                    raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
                table = dt.table
                rules = list(rules_for(await doctype_registry.list_all(), doctype))
                if rules:
                    raise ValueError(
                        _("Fast delete skips the rules of the links here: %(links)s")
                        % {"links": ", ".join(r.key for r in rules)}
                    )

                if dt.number_field:
                    raise ValueError(
                        _("Fast delete would remove registered documents of “%(doctype)s”")
                        % {"doctype": _(dt.label)}
                    )

                deleted = 0
                while True:
                    rows = await documents.get_list(
                        doctype,
                        filters=filters,
                        search=search,
                        fields=["name"],
                        limit=batch_size,
                        page=1,
                    )
                    names = [str(r["name"]) for r in rows]
                    if not names:
                        break

                    # 1. Main rows
                    result = cast(
                        CursorResult,
                        await session.execute(sa_delete(table).where(table.c.name.in_(names))),
                    )
                    # 2. Their child rows, MultiLinks and search-index entries
                    await delete_child_rows(session, dt, names)
                    await session.execute(
                        sa_delete(MULTI_LINK_TABLE).where(
                            MULTI_LINK_TABLE.c.parent_doctype == doctype,
                            MULTI_LINK_TABLE.c.parent_name.in_(names),
                        )
                    )
                    await session.execute(
                        sa_delete(_search_index_table).where(
                            _search_index_table.c.doctype == doctype,
                            _search_index_table.c.doc_id.in_(names),
                        )
                    )
                    batch_deleted = result.rowcount or 0
                    deleted += batch_deleted

                    await self._manager.send_to_user(
                        user,
                        {"event": "bulk_delete_progress", "data": {"done": deleted, "errors": 0}},
                    )
                    if batch_deleted == 0 or len(names) < batch_size:
                        break

                # 4. Summary ActivityLog entry
                try:
                    dt_log = await doctype_registry.get_meta("ActivityLog")
                    if dt_log is None:
                        raise ValueError(
                            _("DocType “%(doctype)s” not found") % {"doctype": "ActivityLog"}
                        )
                    t_log = dt_log.table
                    now = datetime.now(UTC)
                    table_cols = {c.name for c in t_log.c}
                    log_row: dict[str, Any] = {
                        "name": uuid.uuid4().hex[:10],
                        "ref_doctype": doctype,
                        "doc_id": "fast-bulk-delete",
                        "user": user,
                        "action": "Delete",
                        "details": {"count": deleted, "fast": True},
                        "owner": user,
                        "created_at": now,
                        "modified_at": now,
                        "modified_by": user,
                    }
                    await session.execute(
                        t_log.insert().values(
                            **{k: v for k, v in log_row.items() if k in table_cols}
                        )
                    )
                except Exception:
                    log.warning("fast_delete.activity_log_failed", doctype=doctype)

                await session.flush()

            log.info("fast_delete.done", doctype=doctype, deleted=deleted, user=user)
            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    "data": {"deleted": deleted, "total": deleted, "errors": []},
                },
            )

        except Exception as e:
            log.exception("fast_delete.failed", doctype=doctype, error=str(e))
            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_done",
                    "data": {"deleted": 0, "total": 0, "errors": [str(e)]},
                },
            )

    def _make_progress_cb(self, user: str, total: int) -> ProgressCallback:
        async def _progress(done: int, _total: int, error_count: int) -> None:
            await self._manager.send_to_user(
                user,
                {
                    "event": "bulk_delete_progress",
                    "data": {"done": done, "total": total, "errors": error_count},
                },
            )

        return _progress
