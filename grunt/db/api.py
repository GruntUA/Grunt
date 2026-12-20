"""Grunt database API helpers."""

from collections.abc import Collection
from typing import Any, Literal, cast, overload

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from grunt.db.cached import cached_row, cached_value
from grunt.db.written import written
from grunt.errors import not_found, unprocessable
from grunt.i18n import _
from grunt.local import _session_ctx
from grunt.metadata.registry import doctype_registry
from grunt.query import run
from grunt.query.nodes import TRUE, Expr, and_, conjuncts, or_
from grunt.query.query import Query, Sort
from grunt.query.sql import filter_expr, where
from grunt.store.base import SQL
from grunt.store.lookup import store_for, supports
from grunt.utils.attr_dict import AttrDict, DocumentClass, as_row, as_rows
lazy from grunt.document.multi_link import MultiLinkService


def _name(doctype: str | type[DocumentClass]) -> str:
    """The DocType a read names - by its name or its controller class."""
    return doctype if isinstance(doctype, str) else doctype.__doctype__


def sort_spec(order_by: str, order: str, known: Collection[str] | None = None) -> Sort:
    """:meth:`Sort.parse` with a bad spec as a 422 (it comes from the caller)."""
    try:
        return Sort.parse(order_by, order, known=known)
    except ValueError as e:
        raise unprocessable(str(e)) from None


def list_query(
    dt: Any,
    *,
    filters: str | dict[str, Any] | None = None,
    or_filters: dict[str, Any] | None = None,
    fields: list[str] | None = None,
    limit: int | None = None,
    offset: int = 0,
    order_by: str | None = None,
    order: str = "desc",
) -> Query:
    """A :class:`Query` from ``grunt.db``-style arguments: *filters* ANDed,
    *or_filters* ORed (unknown columns skipped in both), sorted by *order_by*
    (``modified_at`` by default; ``"field asc"`` sets the direction too).

    An unknown sort field or a malformed *order_by* is a 422, not a silent
    fallback to another order."""
    any_of = conjuncts(filter_expr(or_filters, dt.columns, dt)) if or_filters else ()
    return Query(
        dt.name,
        where=and_(filter_expr(filters, dt.columns, dt), or_(*any_of) if any_of else TRUE),
        fields=tuple(fields) if fields else None,
        sort=sort_spec(order_by or "modified_at", order, dt.columns),
        limit=limit,
        offset=offset,
    )


def aggregate_query(
    dt: Any,
    *,
    filters: dict[str, Any] | None = None,
    group_by: str | list[str] | None = None,
    aggregations: dict[str, str] | None = None,
    limit: int | None = None,
    order_by: str | None = None,
    order: str = "desc",
) -> Query:
    """A :class:`Query` for :meth:`Store.aggregate` from ``grunt.db.aggregate`` arguments."""
    groups = [group_by] if isinstance(group_by, str) else list(group_by or [])
    return Query(
        dt.name,
        where=filter_expr(filters, dt.columns, dt),
        group_by=tuple(groups),
        aggregates=tuple((aggregations or {}).items()),
        sort=sort_spec(order_by, order) if order_by else None,
        limit=limit,
    )


class GruntDB:
    """Low-level database helpers - accessible as ``grunt.db``.

    All methods are async and operate on the current request session.

    Example::

        name = await grunt.db.get_value("Customer", {"tax_id": "123"}, "full_name")
        await grunt.db.set_value("Customer", customer_id, "status", "Active")
        exists = await grunt.db.exists("Customer", {"email": "a@b.com"})
        rows = await grunt.db.get_all("Customer", filters={"status": "Active"}, limit=10)
    """

    def _session(self) -> AsyncSession:
        s = _session_ctx.get()
        if s is None:
            raise RuntimeError("grunt.db: no active session — are you inside a request or hook?")
        return s

    @staticmethod
    async def _meta(doctype: str) -> Any:
        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
        return dt

    async def _table_meta(self, doctype: str, action: str) -> Any:
        """*doctype*'s meta for a raw table write - refused for a store outside
        SQL (its rows aren't a table; the document pipeline writes them)."""
        dt = await self._meta(doctype)
        if not supports(dt, SQL):
            raise unprocessable(
                _("“%(doctype)s” has no table: grunt.db.%(action)s works on table rows only")
                % {"doctype": doctype, "action": action}
            )
        return dt

    @staticmethod
    def _require_filter(expr: Expr, doctype: str, action: str) -> None:
        """A bulk write whose filters all name unknown columns would hit every row."""
        if expr == TRUE:
            raise ValueError(
                f"grunt.db.{action}({doctype!r}): no filter names a column - refusing to "
                "touch every row"
            )

    @overload
    async def get_value(
        self,
        doctype: str,
        filters: str | dict[str, Any],
        fieldname: list[str],
        *,
        as_dict: Literal[False] = ...,
    ) -> list[Any] | None:
        """Several fields: their values as a list."""

    @overload
    async def get_value[D: DocumentClass](
        self,
        doctype: type[D],
        filters: str | dict[str, Any],
        fieldname: str | list[str],
        *,
        as_dict: Literal[True],
    ) -> D | None:
        """``as_dict=True`` by controller class: those fields as a row of that class."""

    @overload
    async def get_value(
        self,
        doctype: str,
        filters: str | dict[str, Any],
        fieldname: str | list[str],
        *,
        as_dict: Literal[True],
    ) -> AttrDict | None:
        """``as_dict=True``: the fields as an :class:`AttrDict`."""

    @overload
    async def get_value(
        self,
        doctype: str,
        filters: str | dict[str, Any],
        fieldname: str = ...,
        *,
        as_dict: Literal[False] = ...,
    ) -> Any:
        """One field: its value."""

    async def get_value(
        self,
        doctype: str | type[DocumentClass],
        filters: str | dict[str, Any],
        fieldname: str | list[str] = "name",
        *,
        as_dict: bool = False,
    ) -> Any:
        """Return field value(s) from the first document matching *filters*.

        *filters* may be a document name (``str``) or a filter dict::

            # single value
            subject = await grunt.db.get_value("Task", "TASK00002", "subject")

            # multiple values -> list (unpackable)
            subject, desc = await grunt.db.get_value(
                "Task", "TASK00002", ["subject", "description"]
            )

            # as attribute-dict; by controller class - a row of that class
            task = await grunt.db.get_value(
                "Task", "TASK00002", ["subject", "description"], as_dict=True
            )
            task = await grunt.db.get_value(Task, "TASK00002", ["subject"], as_dict=True)
            task.subject

            # first record matching filters
            subject, desc = await grunt.db.get_value(
                "Task", {"status": "Open"}, ["subject", "description"]
            )

        Returns ``None`` when no document matches (or no requested field exists).
        """
        cls = None if isinstance(doctype, str) else doctype
        doctype = _name(doctype)
        dt = await self._meta(doctype)

        async def first(fields: list[str] | None) -> dict[str, Any] | None:
            query = Query(
                doctype,
                where=filter_expr(filters, dt.columns, dt),
                fields=tuple(fields) if fields else None,
                limit=1,
            )
            rows = await run.fetch(query, ignore_permissions=True, session=self._session())
            return rows[0] if rows else None

        if fieldname == "*":
            raise ValueError(
                "grunt.db.get_value(..., '*') is gone - read the row with grunt.db.get_doc()"
            )

        single = isinstance(fieldname, str)
        fields = [fieldname] if single else list(fieldname)
        present = [f for f in fields if f in dt.table.c]
        if not present:
            return None

        values = await first(present)
        if values is None:
            return None
        if as_dict:
            row = AttrDict({f: values.get(f) for f in fields})
            return row if cls is None else cls._from_rows([row], doctype=doctype, partial=True)[0]
        if single:
            return values.get(fields[0])
        return [values.get(f) for f in fields]

    async def set_value(
        self,
        doctype: str,
        doc_id: str,
        fieldname: str | dict[str, Any],
        value: Any = None,
    ) -> None:
        """Update one or more fields on a document.

        A MultiLink field takes a list of linked names and replaces its junction rows.
        """
        dt = await self._table_meta(doctype, "set_value")
        table = dt.table
        values = fieldname if isinstance(fieldname, dict) else {fieldname: value}
        multilinks = {f.fieldname: f for f in dt.get_multilink_fields() if f.fieldname in values}
        if multilinks:
            service = MultiLinkService(self._session())
            for key, field in multilinks.items():
                await service.set_values(
                    dt.name, doc_id, key, field.options or "", list(values[key] or [])
                )
            values = {k: v for k, v in values.items() if k not in multilinks}
        # A raw write skips coerce (NULLs stay NULL), but markup is still sanitized.
        values = {
            key: field.coerce(val)
            if (field := dt.get_field(key)) and field.has_trait("html")
            else val
            for key, val in values.items()
        }
        if values:
            await self._session().execute(
                table.update().where(table.c.name == doc_id).values(values)
            )
        await self._session().flush()
        await written(dt.name, doc_id)

    async def exists(
        self,
        doctype: str,
        filters: str | dict[str, Any],
    ) -> str | None:
        """Return the document name if a match exists, else ``None``."""
        dt = await self._meta(doctype)
        query = Query(
            doctype, where=filter_expr(filters, dt.columns, dt), fields=("name",), limit=1
        )
        rows = await run.fetch(query, ignore_permissions=True, session=self._session())
        return rows[0]["name"] if rows else None

    @overload
    async def get_all(
        self,
        doctype: str | type[DocumentClass],
        *,
        filters: dict[str, Any] | None = ...,
        or_filters: dict[str, Any] | None = ...,
        fields: list[str] | None = ...,
        pluck: str,
        limit: int | None = ...,
        offset: int = ...,
        order_by: str | None = ...,
        order: str = ...,
    ) -> list[Any]:
        """With ``pluck``: that field's values."""

    @overload
    async def get_all[D: DocumentClass](
        self,
        doctype: type[D],
        *,
        filters: dict[str, Any] | None = ...,
        or_filters: dict[str, Any] | None = ...,
        fields: list[str] | None = ...,
        pluck: None = ...,
        limit: int | None = ...,
        offset: int = ...,
        order_by: str | None = ...,
        order: str = ...,
    ) -> list[D]:
        """By controller class: rows of that class (``row.subject`` typed)."""

    @overload
    async def get_all(
        self,
        doctype: str,
        *,
        filters: dict[str, Any] | None = ...,
        or_filters: dict[str, Any] | None = ...,
        fields: list[str] | None = ...,
        pluck: None = ...,
        limit: int | None = ...,
        offset: int = ...,
        order_by: str | None = ...,
        order: str = ...,
    ) -> list[AttrDict]:
        """Without ``pluck``: the rows as :class:`AttrDict` (``row.subject``)."""

    async def get_all(
        self,
        doctype: str | type[DocumentClass],
        *,
        filters: dict[str, Any] | None = None,
        or_filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        pluck: str | None = None,
        limit: int | None = 20,
        offset: int = 0,
        order_by: str | None = None,
        order: str = "desc",
    ) -> list[Any]:
        """Fetch a list of documents: by controller class - rows of that class,
        by DocType name - :class:`AttrDict` rows (``row.subject`` either way)::

            invoices = await grunt.db.get_all(Invoice, fields=["name", "total"])

        A row of the class holds only the fields asked for and no child tables:
        a field it lacks raises ``AttributeError``, and it can't be saved
        (read the document for that).

        No permission checks - ``grunt.get_all`` is the permission-aware
        variant (:func:`grunt.permissions.reads.fetch`; this one is
        :func:`grunt.query.run.fetch`). A MultiLink
        field in ``fields`` comes back as a list of linked names (one extra
        query for the whole page).
        """
        cls = None if isinstance(doctype, str) else doctype
        doctype = _name(doctype)
        dt = await self._meta(doctype)
        query = list_query(
            dt,
            filters=filters,
            or_filters=or_filters,
            fields=[pluck] if pluck else fields,
            limit=limit,
            offset=offset,
            order_by=order_by,
            order=order,
        )
        rows = await run.fetch(query, ignore_permissions=True, session=self._session())
        if pluck:
            return [row.get(pluck) for row in rows]
        if cls is not None:
            return cls._from_rows(rows, doctype=doctype, partial=True)
        return as_rows(rows)

    async def get_single_value(self, doctype: str, fieldname: str, default: Any = None) -> Any:
        """A field of a singleton DocType, or *default* while it is ``None``
        (``0``, ``False`` and ``""`` are values) - from the cache, see
        :meth:`get_cached_doc`::

            minutes = await grunt.db.get_single_value("SystemSettings", "session_timeout", 60)
        """
        return await cached_value(_name(doctype), None, fieldname, default)

    @overload
    async def get_cached_doc[D: DocumentClass](
        self, doctype: type[D], name: str | None = None
    ) -> D:
        """By controller class: the document as that class."""

    @overload
    async def get_cached_doc(self, doctype: str, name: str | None = None) -> AttrDict:
        """By DocType name: the document as an :class:`AttrDict`."""

    async def get_cached_doc(
        self, doctype: str | type[DocumentClass], name: str | None = None
    ) -> Any:
        """The whole document *name* (a singleton needs none), child tables
        included - read once per process and kept until it is written, here and
        in every other process. Raises 404 if missing.

        For what is read far more often than written - settings, a company, a
        currency. No permission checks (like the rest of ``grunt.db``); each
        call returns its own copy, safe to change. The typed form is the
        controller's own: ``await SystemSettings.get_cached()``::

            settings = await grunt.db.get_cached_doc("MltPortalSettings")
            company = await grunt.db.get_cached_doc("Company", "ACME")
        """
        cls = None if isinstance(doctype, str) else doctype
        row = await cached_row(_name(doctype), name)
        if cls is None:
            return as_row(row)
        return cls._from_rows([row], doctype=cls.__doctype__)[0]

    async def get_cached_value(
        self, doctype: str, name: str | None, fieldname: str, default: Any = None
    ) -> Any:
        """One field of :meth:`get_cached_doc`, or *default* while it is ``None``::

        currency = await grunt.db.get_cached_value("Company", "ACME", "currency")
        """
        return await cached_value(_name(doctype), name, fieldname, default)

    @overload
    async def get_doc[D: DocumentClass](self, doctype: type[D], name: str) -> D | None:
        """By controller class: the row as that class."""

    @overload
    async def get_doc(self, doctype: str, name: str) -> AttrDict | None:
        """By DocType name: the row as an :class:`AttrDict`."""

    async def get_doc(self, doctype: str | type[DocumentClass], name: str) -> Any:
        """Return a single document's row by name, or ``None`` if not found -
        by controller class a row of that class, by DocType name an :class:`AttrDict`.

        Low-level - no permission guards, no child tables. Use ``grunt.get_doc``
        for authenticated reads of the whole document. A document outside SQL
        comes from its store.
        """
        cls = None if isinstance(doctype, str) else doctype
        doctype = _name(doctype)
        dt = await self._meta(doctype)
        found: AttrDict | None
        if not supports(dt, SQL):
            doc = await store_for(dt, self._session()).get(name, expand=[])
            found = as_row(doc) if doc is not None else None
        else:
            table = dt.table
            stmt = select(table).where(table.c.name == name).limit(1)
            result = await self._session().execute(stmt)
            row = result.first()
            found = AttrDict(row._mapping) if row else None
        if found is None or cls is None:
            return found
        return cls._from_rows([found], doctype=doctype, partial=True)[0]

    async def count(
        self,
        doctype: str,
        filters: dict[str, Any] | None = None,
        or_filters: dict[str, Any] | None = None,
    ) -> int:
        """Count documents matching optional filters (``or_filters`` - as in get_all)."""
        dt = await self._meta(doctype)
        query = list_query(dt, filters=filters, or_filters=or_filters)
        return await run.count(query, ignore_permissions=True, session=self._session())

    async def delete(
        self,
        doctype: str,
        filters: dict[str, Any],
    ) -> int:
        """Bulk-delete documents matching filters without running lifecycle hooks."""
        if not filters:
            raise ValueError("grunt.db.delete requires at least one filter.")

        dt = await self._table_meta(doctype, "delete")
        table = dt.table

        expr = filter_expr(filters, dt.columns, dt)
        self._require_filter(expr, doctype, "delete")
        stmt = await where(table.delete(), expr, table, dt.name)

        result = await self._session().execute(stmt)
        await self._session().flush()
        await written(dt.name)
        return cast(CursorResult, result).rowcount

    async def insert_one(self, doctype: str, values: dict[str, Any]) -> None:
        """Insert a single row into a DocType table and flush the session.

        This helper performs a direct table insert without lifecycle hooks.
        Caller is responsible for providing required standard fields
        (`name`, timestamps, owner, etc.) when needed.
        """
        dt = await self._table_meta(doctype, "insert_one")
        table = dt.table
        await self._session().execute(table.insert().values(**values))
        await self._session().flush()
        await written(dt.name, values.get("name"))

    async def insert_many(self, doctype: str, rows: list[dict[str, Any]]) -> int:
        """Insert multiple rows into a DocType table and flush the session."""
        if not rows:
            return 0

        dt = await self._table_meta(doctype, "insert_many")
        table = dt.table
        result = await self._session().execute(table.insert(), rows)
        await self._session().flush()
        await written(dt.name)
        return cast(CursorResult, result).rowcount or len(rows)

    async def bulk_update(
        self,
        doctype: str,
        filters: dict[str, Any],
        values: dict[str, Any],
    ) -> int:
        """Update multiple rows matching exact-match filters and flush session."""
        dt = await self._table_meta(doctype, "bulk_update")
        table = dt.table

        update_values = {k: v for k, v in values.items() if k in table.c}
        if not update_values:
            return 0

        expr = filter_expr(filters, dt.columns, dt)
        self._require_filter(expr, doctype, "bulk_update")
        stmt = await where(update(table).values(**update_values), expr, table, dt.name)

        result = await self._session().execute(stmt)
        await self._session().flush()
        await written(dt.name)
        return cast(CursorResult, result).rowcount or 0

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
        """Fetch aggregated data (GROUP BY, SUM, COUNT, etc).

        No permission checks - ``grunt.aggregate`` is the permission-aware
        variant. ``group_by`` entries may bucket a date: ``date(field)``,
        ``day/month/quarter/year(field)``. ``order_by`` - a group or an
        aggregation label, or a column.
        """
        dt = await self._meta(doctype)
        query = aggregate_query(
            dt,
            filters=filters,
            group_by=group_by,
            aggregations=aggregations,
            limit=limit,
            order_by=order_by,
            order=order,
        )
        return await run.aggregate(query, ignore_permissions=True, session=self._session())


db = GruntDB()
"""The one :class:`GruntDB` - stateless, it reads through the context's session.
App code reaches it as ``grunt.db``; the core imports it from here."""
