"""Document CRUD and queries with permissions - what ``grunt.get_doc``,
``grunt.get_list``, ``grunt.new_doc`` ... run.

One instance, :data:`documents`, with the query and document caches: the
``grunt`` facade binds its functions, and the layers below the facade
(services, the pipeline's own helpers) call it directly - never ``grunt.*``.
"""

import copy
import dataclasses
import functools
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, overload

from fastapi import HTTPException

from grunt.cache.document_cache import DocumentCache
from grunt.cache.query_cache import QueryCache
from grunt.config import settings
from grunt.db.api import GruntDB, db
from grunt.db.cached import forget_cached
from grunt.db.profiler import profile
from grunt.db.written import on_written, written
from grunt.document import collection
from grunt.document.validation import refuse_set_once_changes
from grunt.errors import forbidden, not_found, unprocessable
from grunt.events import fire
from grunt.i18n import _
from grunt.local import (
    ignoring_permissions,
    require_engine,
    require_session,
    require_session_user,
)
from grunt.log import log
from grunt.metadata.compiler import STANDARD_COLUMNS
from grunt.metadata.registry import doctype_registry
from grunt.naming.service import naming_service
from grunt.permissions.guards import (
    apply_hidden_fields_to_doc,
    apply_hidden_fields_to_rows,
    doc_guard,
    read_guard,
    write_guard,
)
from grunt.permissions.rbac import permission_checker
from grunt.permissions.roles import get_roles
from grunt.site.settings import load_site_rounding
from grunt.utils.attr_dict import AttrDict, as_row, as_rows
from grunt.workflow.registry import get_active_workflow
lazy from grunt.db.api import aggregate_query, list_query
lazy from grunt.document.base import Document, load_document, new_document, use_document_api
lazy from grunt.document.document_list import DocumentList
lazy from grunt.document.formula import evaluate_read_formulas
lazy from grunt.permissions import reads
lazy from grunt.permissions.query import read_predicate
lazy from grunt.query import nodes as q
lazy from grunt.query.aggregates import group_field, parse_aggregation
lazy from grunt.query.nodes import linked_doctypes
lazy from grunt.query.parse import FILTER_OPS, filter_keys
lazy from grunt.query.query import Query
lazy from grunt.query.sql import filter_expr
lazy from grunt.store.base import AGGREGATE, SQL
lazy from grunt.store.lookup import supports


def _may_ignore_permissions[**P, R](method: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """``ignore_permissions=True`` runs the call past the permission checks,
    as the system, while what it writes keeps the caller's name
    (:func:`grunt.local.ignoring_permissions`) - Frappe's ``ignore_permissions``.
    For service code that writes or reads on the user's behalf (an activity
    log, a session, a token); the bypass stays visible at the call."""

    @functools.wraps(method)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:  # typed by the signature above
        if kwargs.get("ignore_permissions"):
            with ignoring_permissions():
                return await method(*args, **kwargs)
        return await method(*args, **kwargs)

    return wrapper


async def _answer(
    doctype: str, user: str, doc: dict[str, Any], hidden: frozenset[str], method: str
) -> AttrDict:
    """The written *doc* as its writer may see it: read hooks mask secrets here
    as in any read. A copy - side effects after the commit still use *doc*."""
    row = as_row(apply_hidden_fields_to_doc(copy.deepcopy(doc), hidden))
    await fire("after_read", doctype=doctype, user=user, doc=row, method=method)
    return row


class DocumentAPI:
    """Document CRUD and list/query with permissions (see the module doc).

    Guard/identity logic comes from :mod:`grunt.local` and
    :mod:`grunt.permissions.guards`; ``db`` and the caches are its own.
    """

    def __init__(self) -> None:
        self.db = db
        self.query_cache = QueryCache()
        self.doc_cache = DocumentCache()
        self.query_cache.subscribe()
        self.doc_cache.subscribe()
        on_written("documents", self._drop_caches)

    db: GruntDB
    query_cache: QueryCache
    doc_cache: DocumentCache

    def _is_read_only_doctype(self, dt: Any) -> bool:
        """True when DocType has explicit permissions and none allow mutation."""
        perms = getattr(dt, "permissions", []) or []
        if not perms:
            return False
        return not any(p.grants(a) for p in perms for a in ("write", "create", "delete"))

    @staticmethod
    async def _access_key(dt: Any, user: Any) -> str | None:
        """What the user may see of *dt*, as part of a query-cache key: their
        roles (hidden fields) and their row predicate (``match``, User
        Permissions). A change to either is a different key, so a revoked role
        or tightened rule never serves the wider cached result.

        ``None`` - not cacheable: the predicate reads other DocTypes (shares,
        inherited or child access), whose changes don't invalidate this cache.
        """
        predicate = await read_predicate(user, dt)
        if linked_doctypes(predicate):
            return None
        roles = sorted(await get_roles(user))
        return repr((roles, predicate))

    async def _drop_caches(self, doctype: str, names: list[str] | None) -> None:
        """Forget what the list and document caches keep of a write - a
        :func:`grunt.db.written.written` listener, so it runs for every write,
        through this API or past it (``await doc.save()``, ``grunt.db``)."""
        try:
            await self.query_cache.invalidate_doctype(doctype)
        except Exception as exc:  # a cache must not fail the write
            log.warning("query_cache.invalidate_failed", doctype=doctype, error=str(exc))
        try:
            if names is None:
                await self.doc_cache.invalidate_doctype(doctype)
            else:
                for name in names:
                    await self.doc_cache.invalidate(doctype, name)
        except Exception as exc:
            log.warning("doc_cache.invalidate_failed", doctype=doctype, error=str(exc))

    async def _load(
        self, doctype: str, id_or_name: str | None, user: Any, expand: list[str] | None = None
    ) -> Document:

        return await load_document(
            doctype,
            id_or_name,
            expand=expand,
            session=require_session(),
            engine=require_engine(),
        )

    async def _new(self, doctype: str, data: dict[str, Any], user: Any) -> Document:

        return await new_document(doctype, data, session=require_session(), engine=require_engine())

    @overload
    async def get_doc(
        self,
        doctype: str,
        id_or_name: str | None = None,
        *,
        expand: list[str] | None = None,
        ignore_permissions: bool = False,
    ) -> AttrDict:
        """By DocType name: the document as an :class:`AttrDict` (``doc.status``)."""

    @overload
    async def get_doc(self, doctype: dict[str, Any]) -> Document:
        """From a document dict: a new, unsaved :class:`Document`."""

    @_may_ignore_permissions
    @profile("grunt.get_doc")
    async def get_doc(self, doctype, id_or_name=None, *, expand=None, ignore_permissions=False):
        """Fetch a single document by id or name.

        By DocType name - an :class:`AttrDict`, for code that only learns the
        DocType at run time. The typed read is the controller's own:
        ``await Order.get_doc(order_id)``::

            order = await grunt.get_doc("Order", order_id)

        For a singleton DocType the id is optional - there is only one row::

            settings = await grunt.get_doc("SystemSettings")

        A document's JSON (its ``"doctype"`` key names the DocType, child rows
        included) gives a new, unsaved controller - the caller's ``create``
        permission is checked here::

            todo = await grunt.get_doc({"doctype": "ToDo", "description": "Call"})
            await todo.insert()
        """
        if isinstance(doctype, dict):
            target = doctype.get("doctype")
            if not isinstance(target, str) or not target:
                raise ValueError("Document JSON has no 'doctype'")
            _dt, user, _session = await write_guard(target, "create")
            return await self._new(target, copy.deepcopy(doctype), user)

        dt, user, hidden_fields = await read_guard(doctype)
        await fire("before_read", doctype=doctype, user=user, doc_id=id_or_name)
        doc = (await self._load(doctype, id_or_name, user, expand)).data
        await permission_checker.require(dt, "read", doc, user=user)
        doc = as_row(apply_hidden_fields_to_doc(doc, hidden_fields))
        await fire("after_read", doctype=doctype, user=user, doc=doc)
        return doc

    async def find_doc(
        self,
        doctype: str,
        id_or_name: str | None = None,
        *,
        expand: list[str] | None = None,
    ) -> AttrDict | None:
        """Like :meth:`get_doc`, but returns ``None`` instead of raising 404."""
        try:
            return await self.get_doc(doctype, id_or_name, expand=expand)
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    # Reads by controller class - behind Document.get_doc / find_doc / get_list

    @_may_ignore_permissions
    @profile("grunt.get_doc")
    async def doc_of[D: Document](
        self,
        cls: type[D],
        id_or_name: str | None = None,
        *,
        expand: list[str] | None = None,
        ignore_permissions: bool = False,
    ) -> D:
        """The document *id_or_name* as an instance of *cls* (``Cls.get_doc``)."""
        name = cls.__doctype__
        dt, user, hidden_fields = await read_guard(name)
        await fire("before_read", doctype=name, user=user, doc_id=id_or_name)
        data = (await self._load(name, id_or_name, user, expand)).data
        await permission_checker.require(dt, "read", data, user=user)
        data = apply_hidden_fields_to_doc(data, hidden_fields)
        await fire("after_read", doctype=name, user=user, doc=data)
        # The registered controller, when it extends the class asked for
        # (doctype_mixins / override_doctype_class of other apps).
        doc = cls._from_rows([data], doctype=name, hidden=hidden_fields)[0]
        doc.session = require_session()
        return doc

    async def find_doc_of[D: Document](
        self, cls: type[D], id_or_name: str | None = None, *, expand: list[str] | None = None
    ) -> D | None:
        """Like :meth:`doc_of`, but ``None`` instead of raising 404 (``Cls.find_doc``)."""
        try:
            return await self.doc_of(cls, id_or_name, expand=expand)
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            raise

    @_may_ignore_permissions
    @profile("grunt.get_list")
    async def list_of[D: Document](
        self,
        cls: type[D],
        *,
        filters: dict[str, Any] | None = None,
        or_filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        limit: int | None = 20,
        page: int = 1,
        order_by: str = "modified_at",
        order: str = "desc",
        ignore_permissions: bool = False,
    ) -> list[D]:
        """Rows of *cls*'s DocType the user may read, as instances of *cls*
        (``Cls.get_list``) - stored values (datetimes stay datetimes), hidden
        fields left out, read hooks fired; a row holds only the fields asked
        for and no child tables."""
        doctype = cls.__doctype__
        dt, user, hidden_fields = await read_guard(doctype)
        offset = max(page - 1, 0) * (limit or 0)
        await fire(
            "before_read",
            doctype=doctype,
            user=user,
            filters=filters,
            fields=fields,
            limit=limit,
            offset=offset,
            order_by=order_by,
            order=order,
            method="get_list",
        )
        # The read hooks get each row's identity (a masking hook looks the row
        # up by it) - left out of the rows again when not asked for.
        asked = list(fields or ())
        bare = bool(asked) and "name" not in asked and "*" not in asked
        # The list's own rules - the controller's list_filter_extra, __child_of
        # subtrees - as get_list; the row-level gate (match rules, scopes,
        # shares) comes with reads.fetch.
        query = list_query(
            dt,
            or_filters=or_filters,
            fields=["name", *asked] if bare else fields,
            limit=limit,
            offset=offset,
            order_by=order_by,
            order=order,
        )
        rules = await collection.list_where(require_session(), dt, filters)
        query = dataclasses.replace(query, where=q.and_(rules, query.where))
        rows = await reads.fetch(query, user=user)
        if query.fields is None:
            # A whole row (fields None or []) holds its virtual fields too
            # (ToDo.is_overdue), as get_list.
            for row in rows:
                await evaluate_read_formulas(dt.doc, row)
        apply_hidden_fields_to_rows(rows, hidden_fields)
        await fire("after_read", doctype=doctype, user=user, data=rows, method="get_list")
        if bare:
            for row in rows:
                row.pop("name", None)
        docs = cls._from_rows(rows, doctype=doctype, partial=True, hidden=hidden_fields)
        if docs:
            session = require_session()
            for doc in docs:
                doc.__dict__["session"] = session
        return docs

    async def get_doc_instance(self, doctype: str, id_or_name: str) -> Document:
        """Fetch a document and return it as an instantiated controller."""
        dt, user, hidden_fields = await read_guard(doctype)
        doc = await self._load(doctype, id_or_name, user)
        await permission_checker.require(dt, "read", doc.data, user=user)
        doc.data = apply_hidden_fields_to_doc(doc.data, hidden_fields)
        doc._wrap_children()
        return doc

    @_may_ignore_permissions
    async def new_doc(
        self,
        doctype: str,
        data: dict[str, Any],
        *,
        ignore_required: bool = False,
        ignore_permissions: bool = False,
    ) -> AttrDict:
        """Create a new document and return it (an :class:`AttrDict`: ``doc.name``).

        Lifecycle hooks (notifications, assignment rules, backlink sync, activity
        log) fire inside the insert pipeline itself, so they run identically here
        and via ``Document.insert()`` - see ``DocumentLifecycleMixin._insert``.
        """
        _dt, user, _session = await write_guard(doctype, "create")
        doc = await self._new(doctype, dict(data), user)
        created = await doc._insert(ignore_required=ignore_required)
        try:
            _, _, hidden_fields = await read_guard(doctype)
        except HTTPException:
            # A role granted "create" but no "read" at all (e.g. a public
            # WebForm's Guest - create-only by design, so anonymous submitters
            # can't list or re-read other people's submissions) still gets its
            # own just-created document back: create permission is already the
            # trust boundary here, and there is no read-permission rule to mask
            # fields against for a role that holds none.
            hidden_fields = frozenset()
        return await _answer(doctype, user, created, hidden_fields, "new_doc")

    @_may_ignore_permissions
    async def save_doc(
        self,
        doctype: str,
        id_or_name: str,
        data: dict[str, Any],
        *,
        ignore_required: bool = False,
        ignore_permissions: bool = False,
    ) -> AttrDict:
        """Update an existing document and return the updated version (an :class:`AttrDict`).

        See :meth:`new_doc` - lifecycle hooks fire inside the update pipeline.
        """
        _dt, user, _session = await write_guard(doctype, "write")
        doc = await self._new(doctype, {}, user)
        updated = await doc._update(id_or_name, data, ignore_required=ignore_required)
        _, _, hidden_fields = await read_guard(doctype)
        return await _answer(doctype, user, updated, hidden_fields, "save_doc")

    @_may_ignore_permissions
    async def delete_doc(
        self,
        doctype: str,
        id_or_name: str,
        replace_with: str | None = None,
        *,
        link_actions: dict[str, str] | None = None,
        ignore_permissions: bool = False,
    ) -> None:
        """Delete a document.

        See :meth:`new_doc` - lifecycle hooks fire inside the delete pipeline.

        ``replace_with`` repoints every reference to the deleted document at
        this surviving document of the same DocType before removal.
        ``link_actions`` - ``{"<DocType>.<field>": "clear" | "cascade" | "keep"}``,
        the choice for link fields whose ``on_delete`` is ``ask``.
        """
        _dt, user, _session = await write_guard(doctype, "delete")
        doc = await self._new(doctype, {"name": id_or_name}, user)
        await doc._delete(replace_with=replace_with, link_actions=link_actions)

    async def rename_doc(self, doctype: str, old_id: str, new_id: str) -> dict[str, Any]:
        """Rename a document and cascade all references."""
        dt, user, session = await write_guard(doctype, "write")
        await fire(
            "before_rename",
            doctype=doctype,
            old_id=old_id,
            new_id=new_id,
            user=user,
            session=session,
        )

        res = await collection.rename_document(
            require_session(), require_engine(), doctype, old_id, new_id, user
        )

        await fire(
            "after_rename",
            doctype=doctype,
            old_id=old_id,
            new_id=new_id,
            doc=res,
            user=user,
            session=session,
        )
        await written(doctype, [old_id, new_id])
        forget_cached()  # links to it in other documents were rewritten too
        return res

    async def bulk_delete_docs(
        self,
        doctype: str,
        ids: list[str],
        *,
        replace_with: str | None = None,
        link_actions: dict[str, str] | None = None,
        progress_cb: Any | None = None,
    ) -> tuple[int, list[str]]:
        """Delete multiple documents in a single transaction.

        Every document goes through the delete pipeline like :meth:`delete_doc`
        - checks, ``before_delete`` / ``after_delete`` events and hooks - only
        the writes are batched (``collection.bulk_delete``): one DELETE with
        child rows, MultiLink relations and search entries, one ActivityLog
        INSERT. ``after_delete`` handlers get ``bulk=True``.

        Returns ``(deleted_count, errors)`` where ``errors`` items are
        formatted as ``"<doc_id>: <message>"``.
        """
        if not ids:
            return 0, []

        _dt, user, session = await write_guard(doctype, "delete")
        engine = require_engine()

        deleted, errors = await collection.bulk_delete(
            session,
            engine,
            doctype,
            ids,
            user,
            replace_with=replace_with,
            link_actions=link_actions,
            progress_cb=progress_cb,
        )

        await written(doctype, ids)  # one batch, past the lifecycle
        return deleted, errors

    @profile("grunt.get_list")
    @_may_ignore_permissions
    async def get_list(
        self,
        doctype: str,
        *,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        limit: int = 20,
        page: int = 1,
        order_by: str = "modified_at",
        order: str = "desc",
        search: str | None = None,
        cursor: str | None = None,
        include_total: bool = True,
        ignore_permissions: bool = False,
    ) -> DocumentList[AttrDict]:
        """Fetch a guarded, field-masked page of documents (with pagination meta).

        The single read entry point: applies read_guard, before/after_read hooks
        and hidden-field masking. Returns a :class:`DocumentList` (``.meta``,
        ``to_dict()`` - pagination) of :class:`AttrDict` rows shaped for the API:
        datetimes as ISO strings, Link titles added. For code that only learns
        the DocType at run time - the typed read is ``await Order.get_list(...)``
        (stored values, rows of the class)::

            open_orders = await grunt.get_list("Order", filters={"status": "Open"})

        ``include_total=False`` skips the pagination ``COUNT(*)`` query for
        call sites that never read ``meta.total`` (e.g. sidebar widgets).
        """
        dt, user, hidden_fields = await read_guard(doctype)
        await fire(
            "before_read",
            doctype=doctype,
            user=user,
            filters=filters,
            fields=fields,
            limit=limit,
            page=page,
            order_by=order_by,
            order=order,
            search=search,
        )

        result = None
        # Only rows that change through create/update/delete - the paths that
        # invalidate this cache (grunt.db.written) - are cached: a store
        # outside SQL (ring buffer, external API, ...) changes on its own, and a
        # cached snapshot of it could go stale forever.
        cache_eligible = (
            settings.query_cache_enabled and supports(dt, SQL) and self._is_read_only_doctype(dt)
        )
        cache = getattr(self, "query_cache", None)
        cache_key: str | None = None

        # Keyset (cursor) pages are not cached - the cursor already scopes them.
        access = (
            await self._access_key(dt, user)
            if cache_eligible and cache is not None and cursor is None
            else None
        )
        if access is not None and cache is not None:
            cache_key = cache.build_key(
                doctype=doctype,
                user=user,
                access=access,
                filters=filters,
                fields=fields,
                limit=limit,
                page=page,
                order_by=order_by,
                order=order,
                search=search,
                include_total=include_total,
            )
            result = await cache.get_list(cache_key)

        if result is None:
            result = await collection.list_documents(
                require_session(),
                doctype,
                user,
                page=page,
                per_page=limit,
                sort_by=order_by,
                sort_order=order,
                filters=filters,
                search=search,
                fields=fields,
                cursor=cursor,
                include_total=include_total,
            )
            if cache_key and cache is not None:
                await cache.set_list(cache_key, result)
        else:
            # Protect cached object from accidental in-request mutation.
            result = copy.deepcopy(result)

        apply_hidden_fields_to_rows(result, hidden_fields)
        as_rows(result)
        await fire("after_read", doctype=doctype, user=user, data=result)
        return result

    async def bulk_insert(
        self,
        doctype: str,
        records: list[dict[str, Any]],
    ) -> list[str]:
        """Create multiple documents in a single database round-trip."""
        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
        table = dt.table
        user = require_session_user()
        session = require_session()

        now = datetime.now(UTC)
        rows: list[dict[str, Any]] = []
        names: list[str] = []

        for rec in records:
            doc_name = await naming_service.new_name(dt, rec, session, honor_explicit=False)
            names.append(doc_name)
            row = {k: v for k, v in rec.items() if k in table.c}
            standard = {
                "name": doc_name,
                "owner": user,
                "created_at": now,
                "modified_at": now,
                "modified_by": user,
            }
            for k, v in standard.items():
                if k in table.c:
                    row[k] = v
            rows.append(row)

        await self.db.insert_many(doctype, rows)
        log.info("grunt.bulk_insert", doctype=doctype, count=len(rows))
        return names

    async def bulk_update(
        self,
        doctype: str,
        filters: dict[str, Any],
        values: dict[str, Any],
    ) -> int:
        """Update multiple documents matching ``filters`` in a single query."""
        user = require_session_user()

        update_values = dict(values)
        update_values["modified_at"] = datetime.now(UTC)
        update_values["modified_by"] = user

        row_count = await self.db.bulk_update(doctype, filters, update_values)
        log.info("grunt.bulk_update", doctype=doctype, rows=row_count)
        return row_count

    @profile("grunt.count")
    async def count(
        self,
        doctype: str,
        *,
        filters: dict[str, Any] | None = None,
        respect_permissions: bool = False,
    ) -> int:
        """Count documents matching optional filters.

        By default this is a raw table count (no permission check) - many
        internal callers (bootstrap, formulas, background jobs) rely on that.
        Pass ``respect_permissions=True`` to apply the same row-level ``match``
        filter ``grunt.get_list`` uses, so the number never includes rows the
        list view would hide. The internal system context sees the full count
        either way.

        Permission-aware counts are cached per (doctype, user, filters) - cheap
        to keep fresh because every create/update/delete already invalidates
        the doctype's cache entries (see :mod:`grunt.db.written`), so the
        TTL only covers the gap until that invalidation lands (e.g. a write
        made outside the ORM, or a Redis hiccup), not routine staleness.
        """
        if not respect_permissions:
            return await self.db.count(doctype, filters=filters)

        user = require_session_user()
        cache = getattr(self, "query_cache", None)
        cache_key: str | None = None
        # A store outside SQL changes outside the pipeline - never cached.
        dt = await doctype_registry.get_meta(doctype)
        access = (
            await self._access_key(dt, user)
            if settings.query_cache_enabled and cache is not None and dt and supports(dt, SQL)
            else None
        )
        if access is not None and cache is not None:
            cache_key = cache.build_count_key(
                doctype=doctype,
                user=user,
                access=access,
                filters=filters,
            )
            cached = await cache.get_count(cache_key)
            if cached is not None:
                return cached

        result = await collection.count_documents(require_session(), doctype, user, filters=filters)
        if cache_key is not None and cache is not None:
            await cache.set_count(cache_key, result)
        return result

    @profile("grunt.aggregate")
    async def aggregate(
        self,
        doctype: str,
        *,
        filters: dict[str, Any] | None = None,
        group_by: str | list[str] | None = None,
        aggregations: dict[str, str] | None = None,
        limit: int | None = None,
        order_by: str | None = None,
        order: str = "desc",
    ) -> list[dict[str, Any]]:
        """GROUP BY / SUM / COUNT over the rows the current user may read.

        Same arguments as ``grunt.db.aggregate``, but read permission, row-level
        ``match`` rules and shares apply, and permission-hidden fields can be
        neither grouped, aggregated nor filtered on. Without ``aggregations``
        each group gets a ``count``::

            rows = await grunt.aggregate(
                "Invoice",
                filters={"status": "Paid"},
                group_by="month(posting_date)",
                aggregations={"total": "sum(amount)", "n": "count()"},
            )
        """

        dt, user, hidden = await read_guard(doctype)
        if not supports(dt, AGGREGATE):
            raise unprocessable(_("“%(doctype)s” has no table to aggregate") % {"doctype": doctype})

        group_by = [group_by] if isinstance(group_by, str) else list(group_by or [])
        aggregations = aggregations or {"count": "count()"}
        referenced: set[str] = set()
        for gb in group_by:
            referenced.add(group_field(gb))
        for expr in (aggregations or {}).values():
            try:
                field = parse_aggregation(expr)[1]
            except ValueError as e:
                raise unprocessable(str(e)) from None
            if field and field != "*":
                referenced.add(field)
        try:
            keys = list(filter_keys(filters or {}))
        except ValueError as e:
            raise unprocessable(str(e)) from None
        for key in keys:
            field, _sep, op = key.rpartition("__")
            referenced.add(field if field and op in FILTER_OPS else key)

        columns = dt.columns
        unknown = sorted(referenced - columns)
        if unknown:
            raise unprocessable(_("Unknown fields: %(fields)s") % {"fields": ", ".join(unknown)})
        if referenced & hidden:
            raise forbidden(
                _("Not permitted to use fields: %(fields)s")
                % {"fields": ", ".join(sorted(referenced & hidden))}
            )

        await fire("before_read", doctype=doctype, user=user, filters=filters, method="aggregate")
        query = aggregate_query(
            dt,
            filters=filters,
            group_by=group_by,
            aggregations=aggregations,
            limit=limit,
            order_by=order_by,
            order=order,
        )
        try:
            rows = await reads.aggregate(query, user=user)
        except ValueError as e:
            raise unprocessable(str(e)) from None
        await fire("after_read", doctype=doctype, user=user, data=rows, method="aggregate")
        return rows

    async def exists(
        self,
        doctype: str,
        filters: dict[str, Any] | str,
    ) -> str | None:
        """Return the document id if a matching record exists, otherwise ``None``.

        Unlike ``grunt.db.exists``, this respects the current user's read
        permission - row-level rules and hidden fields included::

            if await grunt.exists("Invoice", {"number": "INV-001", "status": "Unpaid"}):
                ...
        """
        dt, user, _hidden = await read_guard(doctype)
        await fire("before_read", doctype=doctype, user=user, filters=filters, method="exists")
        # The list's read path: row-level rules apply, a hidden field can't be
        # probed by filtering on it.
        query = Query(
            dt.name, where=filter_expr(filters, dt.columns, dt), fields=("name",), limit=1
        )
        rows = await reads.fetch(query, user=user)
        exists = rows[0]["name"] if rows else None
        await fire(
            "after_read",
            doctype=doctype,
            user=user,
            data={"exists": exists},
            method="exists",
        )
        return exists

    async def get_value(
        self,
        doctype: str,
        id_or_name: str,
        fieldname: str,
    ) -> Any:
        """Fetch a single field value from a document.

        Checks read permission on that very document (role ``match`` rules,
        shares, User Permissions) and raises ``403`` if the user has no access
        or asks for a field hidden from them::

            status = await grunt.get_value("Invoice", invoice_id, "status")
        """
        _dt, user, hidden = await read_guard(doctype)
        await doc_guard(doctype, id_or_name, "read")
        asked = {fieldname} if isinstance(fieldname, str) else set(fieldname)
        if asked & hidden:
            raise forbidden(
                _("Not permitted to use fields: %(fields)s")
                % {"fields": ", ".join(sorted(asked & hidden))}
            )
        await fire(
            "before_read",
            doctype=doctype,
            user=user,
            doc_id=id_or_name,
            fieldname=fieldname,
            method="get_value",
        )
        value = await self.db.get_value(doctype, id_or_name, fieldname)
        if value is None and not isinstance(fieldname, str):
            return None
        # The hooks see a row, as from a list - so the ones that mask a field
        # (secrets, hidden values) mask it here too - and what they leave is
        # what the caller gets.
        names = [fieldname] if isinstance(fieldname, str) else list(fieldname)
        values = [value] if isinstance(fieldname, str) else list(value)
        row = {"name": id_or_name, **dict(zip(names, values, strict=True))}
        await fire("after_read", doctype=doctype, user=user, data=row, method="get_value")
        if isinstance(fieldname, str):
            return row.get(fieldname)
        return [row.get(f) for f in names]

    @_may_ignore_permissions
    async def set_value(
        self,
        doctype: str,
        id_or_name: str,
        fieldname: str | dict[str, Any],
        value: Any = None,
        *,
        ignore_permissions: bool = False,
    ) -> None:
        """Update one or more fields directly - lightweight, no lifecycle hooks.

        Checks write permission on that very document - before and after the
        change, so it can't leave the user's scope - and that no field hidden
        from the user, or read-only for them, is set; then issues a single SQL
        UPDATE.
        Use :meth:`save_doc` when you need ``before_save``/``after_save`` hooks
        to run (e.g. validation, audit log)::

            # single field
            await grunt.set_value("Invoice", invoice_id, "status", "Paid")

            # multiple fields at once
            await grunt.set_value("Invoice", invoice_id, {"status": "Paid", "paid_at": now})
        """
        dt, user, _session = await write_guard(doctype, "write")
        row = await doc_guard(doctype, id_or_name, "write")
        await load_site_rounding()  # for the coercion below
        changes = fieldname if isinstance(fieldname, dict) else {fieldname: value}
        names = set(changes)
        locked = (await permission_checker.hidden_fields(dt, user=user)) | (
            await permission_checker.readonly_fields(dt, user=user)
        )
        if names & locked:
            raise forbidden(
                _("Not permitted to change fields: %(fields)s")
                % {"fields": ", ".join(sorted(dt.get_label(f) for f in names & locked))}
            )
        refuse_set_once_changes(dt, changes, row, user)
        # The new values must keep the document in the user's scope (invariant 6).
        await permission_checker.require_in_scope(dt, "write", {**row, **changes}, user=user)
        await self.db.set_value(doctype, id_or_name, fieldname, value)

    async def copy_data(self, doctype: str, id_or_name: str) -> dict[str, Any]:
        """The values a copy of a document starts with - what "Duplicate" and
        :meth:`copy_doc` carry over.

        Left out: the standard columns (``name``, ``owner``, ``created_at``,
        ``modified_at``, ``modified_by``), the ``no_copy`` fields - in child
        rows too - the official number with its date and status, and the
        workflow state with the fields its states set (the copy starts in the
        initial state).
        """
        original = await self.get_doc(doctype, id_or_name)
        skip = {"id", *STANDARD_COLUMNS}
        workflow = await get_active_workflow(doctype)
        if workflow:
            skip.add(workflow.state_field)
            skip.update(s.update_field for s in workflow.states if s.update_field)
        meta = await doctype_registry.get_meta(doctype)
        if meta is not None:
            skip.update(f.fieldname for f in meta.fields if f.no_copy)
            if meta.number_field:  # the copy is not registered yet
                skip |= {meta.number_field, meta.number_date_field}
                if meta.number_on_state:
                    skip.add(meta.status_field)
        data = {k: v for k, v in original.items() if k not in skip}
        if meta is not None:
            await _drop_no_copy_in_children(meta, data)
        return data

    async def copy_doc(
        self,
        doctype: str,
        id_or_name: str,
        *,
        overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a copy of a document and return it.

        Starts from :meth:`copy_data` (no standard columns, ``no_copy`` fields
        or workflow state), then inserts a fresh document. Pass ``overrides``
        to change specific fields on the copy::

            draft = await grunt.copy_doc("Invoice", original_id, overrides={"status": "Draft"})
        """
        data = await self.copy_data(doctype, id_or_name)
        if overrides:
            data.update(overrides)
        return await self.new_doc(doctype, data)


async def _drop_no_copy_in_children(meta: Any, data: dict[str, Any]) -> None:
    """Leave the ``no_copy`` columns out of the child rows being copied."""
    for field in meta.fields:
        rows = data.get(field.fieldname)
        if field.fieldtype != "Table" or not field.options or not isinstance(rows, list):
            continue
        child = await doctype_registry.get_meta(field.options)
        if child is None:
            continue
        drop = {f.fieldname for f in child.fields if f.no_copy}
        if drop:
            data[field.fieldname] = [
                {k: v for k, v in row.items() if k not in drop} if isinstance(row, dict) else row
                for row in rows
            ]


documents = DocumentAPI()
use_document_api(documents)
