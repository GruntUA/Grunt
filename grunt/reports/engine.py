"""Report engine - runs Query/Script/List reports."""

import time
from collections.abc import Callable
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
lazy from openpyxl.cell import Cell

from grunt.auth.current import user_context
from grunt.db.api import db
from grunt.db.dialects import dialect_for
from grunt.db.session import get_engine as _engine_factory
from grunt.document.query import expand_child_of_filters
from grunt.errors import ApplicationError, not_found, unprocessable
from grunt.i18n import _
from grunt.io.exporters.sanitize import escape_formula
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.permissions.query import read_predicate
from grunt.permissions.rbac import permission_checker
from grunt.query.aggregates import DATE_BUCKETS
from grunt.query.parse import split_key
from grunt.query.sql import filter_expr, where
from grunt.reports.access import ACCESS_FIELDS, require_runnable
from grunt.reports.expressions import ExpressionError, compile_expression, fields_of
from grunt.reports.joins import report_source
from grunt.reports.list_options import compile_conditions
from grunt.scripting.safe_globals import build_safe_globals, compile_script
from grunt.store.base import SQL
from grunt.store.lookup import supports
lazy from grunt.document.api import documents

#: Fields of a ``Report`` the engine runs it by (plus :data:`ACCESS_FIELDS`).
REPORT_FIELDS = [
    "name",
    "report_type",
    "query",
    "script",
    "columns",
    "conditions",
    "sort_by",
    "sort_order",
    "row_limit",
    "prepared_report",
    "timeout",
    *ACCESS_FIELDS,
]

#: ``SystemSettings.report_timeout`` when unset, seconds.
DEFAULT_REPORT_TIMEOUT = 120


def _filter_field(key: str) -> str:
    """The field a filter key is on - ``__child_of`` too, which is no query
    operator (expanded to ``__in`` before the query) and ``split_key`` keeps."""
    if key.endswith("__child_of"):
        return key.removesuffix("__child_of")
    return split_key(key)[0]


class ReportEngine:
    async def load(self, report_name: str, user: str, session: AsyncSession) -> dict[str, Any]:
        """The ``Report`` *report_name* (:data:`REPORT_FIELDS`) - if *user* may run it."""
        async with user_context(session, None, user):
            rows = await documents.get_list(
                "Report", filters={"report_name": report_name}, fields=REPORT_FIELDS, limit=1
            )
            if not rows:
                raise HTTPException(
                    status_code=404,
                    detail=_("Report “%(name)s” not found") % {"name": report_name},
                )
            report = rows[0]
            if report.get("ref_doctype") and not await doctype_registry.get_meta(
                report["ref_doctype"]
            ):
                raise not_found(
                    _("DocType “%(doctype)s” not found") % {"doctype": report["ref_doctype"]}
                )
            await require_runnable(report, user)
        return report

    async def run(
        self,
        report_name: str,
        filters: dict,
        user: str,
        session: AsyncSession,
        *,
        background: bool = False,
    ) -> dict[str, Any]:
        """Run the report *report_name* as *user*. *background* - not on screen
        (a prepared report, a scheduled email): no site-wide time limit."""
        report = await self.load(report_name, user, session)
        return await self.execute(report, filters, user, session, background=background)

    async def execute(
        self,
        report: dict[str, Any],
        filters: dict,
        user: str,
        session: AsyncSession,
        *,
        background: bool = False,
    ) -> dict[str, Any]:
        """Run *report* (a row :meth:`load` returned) within its time limit."""
        timeout = report.get("timeout") or None
        if timeout is None and not background:
            timeout = (
                await db.get_single_value(
                    "SystemSettings", "report_timeout", DEFAULT_REPORT_TIMEOUT
                )
                or None
            )
        dialect = dialect_for(session.get_bind())
        try:
            async with dialect.statement_timeout(session, timeout):
                return await self._dispatch(report, filters, user, session)
        except Exception as exc:
            if timeout and dialect.is_timeout(exc):
                raise ApplicationError(
                    _(
                        "Report “%(name)s” ran longer than %(seconds)s s and was stopped. "
                        "Narrow the filters or make it a prepared report."
                    )
                    % {"name": report.get("report_name"), "seconds": timeout},
                    code="REPORT_TIMEOUT",
                ) from exc
            raise

    async def _dispatch(
        self, report: dict[str, Any], filters: dict, user: str, session: AsyncSession
    ) -> dict[str, Any]:
        report_type = report["report_type"]
        if report_type == "Query":
            return await self._run_query_report({"query": report["query"] or ""}, filters, session)
        if report_type == "Script":
            return await self._run_script_report(
                {"script": report["script"] or "", "columns": report.get("columns")},
                filters,
                user,
                session,
            )
        if report_type == "List":
            doctype = report.get("ref_doctype")
            if not doctype:
                raise HTTPException(400, detail=_("List report requires a DocType"))
            return await self._run_list_report(doctype, report, filters, user, session)
        raise HTTPException(
            status_code=400,
            detail=_("Report type “%(type)s” is not supported") % {"type": report_type},
        )

    # Query report

    async def _run_query_report(
        self,
        report: dict,
        filters: dict,
        session: AsyncSession,
        declared_columns: list[dict] | None = None,
    ) -> dict[str, Any]:
        query_str = report.get("query", "").strip()
        if not query_str:
            raise HTTPException(400, detail=_("No query specified"))

        # Security check - allow only SELECT
        try:
            import sqlparse

            parsed = sqlparse.parse(query_str)
            for stmt in parsed:
                stmt_type = stmt.get_type()
                if stmt_type not in ("SELECT", None):
                    raise HTTPException(400, detail=_("Only SELECT is allowed"))
        except ImportError:
            log.debug("suppressed_expected_error", exc_info=True)

        forbidden = ["drop", "delete", "update", "insert", "create", "alter", "truncate"]
        query_lower = query_str.lower()
        for word in forbidden:
            if word in query_lower:
                raise HTTPException(400, detail=_("Forbidden: %(word)s") % {"word": word.upper()})

        start = time.time()
        result = await session.execute(text(query_str))
        keys = list(result.keys())
        rows = [dict(zip(keys, row, strict=False)) for row in result.fetchall()]
        elapsed = int((time.time() - start) * 1000)

        # A caller (e.g. a Script report that only *picked* the SQL) may declare
        # column metadata - labels, fieldtypes, `total` flag. Match it to the
        # SQL result keys by fieldname; fall back to a plain text column.
        declared = {c["fieldname"]: c for c in (declared_columns or []) if c.get("fieldname")}
        columns = [declared.get(k, {"fieldname": k, "label": k, "fieldtype": "Data"}) for k in keys]
        return {
            "columns": columns,
            "data": rows,
            "meta": {"rows": len(rows), "time_ms": elapsed},
        }

    # Script report

    async def _run_script_report(
        self,
        report: dict,
        filters: dict,
        user: str,
        session: AsyncSession,
    ) -> dict[str, Any]:
        """Execute a Python script in the sandbox and return {columns, data}.

        The sandbox has **no** database or network access. The script must
        satisfy exactly one of two output contracts:

        1. ``result = {"columns": [...], "data": [...]}`` - the script builds
           the rows itself from ``filters`` and plain Python. ``columns`` is a
           list of ``{fieldname, label, fieldtype}``; omit it to derive plain
           text columns from the first row's keys.
        2. ``query = "SELECT ..."`` - the script only *chooses* a read-only
           SQL statement (typically per ``db_dialect``), which the engine
           then runs through the same SELECT-only guard as a Query report.

        Injected globals: ``filters`` (dict) and ``db_dialect`` (str, e.g.
        ``"sqlite"`` / ``"postgresql"``).

        Example - portable "size per table" report::

            if db_dialect == "postgresql":
                query = "SELECT ... pg_total_relation_size(c.oid) ..."
            else:
                query = "SELECT ... FROM dbstat ..."
        """
        script_src = report.get("script", "").strip()
        if not script_src:
            raise HTTPException(400, detail=_("No script specified"))

        # Not plain compile()+exec(): see safe_globals.py's module docstring
        # - a restricted __builtins__ dict alone doesn't stop attribute
        # traversal (e.g. str.__mro__[-1].__subclasses__()) from reaching
        # subprocess.Popen and similar regardless of what's in __builtins__.
        # compile_script() (RestrictedPython) is the actual sandbox; this
        # exec() must only ever run code it produced.
        compiled = compile_script(script_src)
        if compiled.errors:
            raise HTTPException(400, detail="; ".join(compiled.errors))
        assert compiled.code is not None  # no errors -> compiled

        engine = await _engine_factory()
        async with user_context(session, engine, user):
            extra_globals = build_safe_globals()
            extra_globals["filters"] = filters
            extra_globals["db_dialect"] = session.get_bind().dialect.name

            # grunt.result will be set by the script
            _grunt_ns = extra_globals.get("grunt") or extra_globals.get("_grunt")

            start = time.time()
            try:
                exec(compiled.code, extra_globals)
            except HTTPException:
                raise
            except Exception as exc:
                log.error("report.script_error", error=str(exc))
                raise HTTPException(
                    500, detail=_("Script execution error: %(error)s") % {"error": exc}
                ) from exc
            elapsed = int((time.time() - start) * 1000)

            result: Any = extra_globals.get("result") or (
                _grunt_ns.result if _grunt_ns and hasattr(_grunt_ns, "result") else None
            )
            script_query = extra_globals.get("query")

        if not isinstance(result, dict) or "data" not in result:
            # Contract 2: the script only picked a read-only SQL statement.
            if isinstance(script_query, str) and script_query.strip():
                return await self._run_query_report(
                    {"query": script_query},
                    filters,
                    session,
                    declared_columns=report.get("columns"),
                )
            raise HTTPException(
                500,
                detail=(
                    _(
                        "The script must assign `result = {'columns': [...], 'data': [...]}` "
                        "or `query = 'SELECT ...'`"
                    )
                ),
            )

        columns = result.get("columns") or [
            {"fieldname": k, "label": k, "fieldtype": "Data"}
            for k in (result["data"][0].keys() if result["data"] else [])
        ]
        return {
            "columns": columns,
            "data": result["data"],
            "meta": {"rows": len(result["data"]), "time_ms": elapsed},
        }

    # List / Dynamic report

    async def _run_list_report(
        self,
        doctype: str,
        report: dict,
        filters: dict,
        user: str,
        session: AsyncSession,
    ) -> dict[str, Any]:
        """Run a dynamic aggregate report against a DocType table.

        ``report["columns"]`` is a list of column definitions::

            [
                {"fieldname": "status", "label": "Status", "group_by": true},
                {"fieldname": "amount", "label": "Total Amount",
                 "aggregation": "sum", "fieldtype": "Float"},
                {"fieldname": "id", "label": "Count",
                 "aggregation": "count", "fieldtype": "Int"},
            ]

        Supported aggregations: ``count``, ``sum``, ``avg``, ``min``, ``max``.
        Columns without an aggregation are treated as GROUP BY columns when
        any aggregation column is present; otherwise a plain SELECT is used.

        A column with an ``expression`` is computed from the fields
        (:mod:`grunt.reports.expressions`); it sorts, filters and aggregates
        like a stored one. One that reads a field the viewer may not see is
        left out, like a field column.
        """
        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
        if not supports(dt, SQL):
            raise HTTPException(
                status_code=400,
                detail=_("“%(doctype)s” has no table to report on") % {"doctype": doctype},
            )
        table = dt.table

        # Permission check
        await permission_checker.require(dt, "read", user=user)

        col_defs: list[dict] = report.get("columns") or []

        # If no column definitions, fall back to in_list_view fields
        if not col_defs:
            col_defs = [
                {"fieldname": f.fieldname, "label": f.label} for f in dt.get_list_view_fields()
            ]

        agg_map: dict[str, Callable[..., Any]] = {
            "count": func.count,
            "sum": func.sum,
            "avg": func.avg,
            "min": func.min,
            "max": func.max,
        }

        dialect = dialect_for(session.get_bind())
        # "none" (the builder's "no aggregation") is not an aggregation.
        has_aggregation = any((c.get("aggregation") or "").lower() in agg_map for c in col_defs)
        select_cols = []
        group_by_cols = []
        group_fields: list[str] = []
        date_groups: dict[str, str] = {}
        order_exprs: dict[str, Any] = {}  # result column -> sortable expression
        result_columns = []

        # Fixed report conditions (always on, unlike the viewer's filters).
        # Drill-down below gets them unexpanded - the list URL carries child_of.
        conditions = compile_conditions(report.get("conditions"))

        # What the viewer may read: the DocType's visible fields, and fields
        # through a Link (``customer.region``) joined with the target's rules.
        filters = {k: v for k, v in filters.items() if v not in (None, "", [])}
        computed = {c["fieldname"]: c["expression"] for c in col_defs if c.get("expression")}
        try:
            reads = {c: fields_of(e) for c, e in computed.items()}
        except ExpressionError as e:
            raise unprocessable(str(e)) from None
        referenced = {c["fieldname"] for c in col_defs if c["fieldname"] not in computed}
        referenced |= {f for fields in reads.values() for f in fields}
        referenced |= {_filter_field(k) for f in (filters, *conditions) for k in f}
        source = await report_source(dt, user, referenced)
        # A computed column joins the source, so filters, conditions and sorting
        # reach it by its fieldname as they reach a stored field.
        for fn, expression in computed.items():
            if reads[fn] & source.withheld:
                continue
            try:
                expr = compile_expression(expression, source.c, dialect.days_between)
            except ExpressionError as e:
                raise unprocessable(f"{fn}: {e}") from None
            source.c.add(expr.label(fn), key=fn)

        for col_def in col_defs:
            fn = col_def["fieldname"]
            label = col_def.get("label", fn)
            agg = (col_def.get("aggregation") or "").lower()
            fieldtype = col_def.get("fieldtype", "Data")

            sa_col = source.c.get(fn)
            if sa_col is None:
                continue  # unknown, or not visible to this viewer

            if agg in agg_map:
                expr = agg_map[agg](sa_col)
                select_cols.append(expr.label(fn))
            elif has_aggregation:
                # Non-aggregated column when aggregation is present -> GROUP BY,
                # optionally by period for a date column.
                bucket = col_def.get("date_group")
                if bucket in DATE_BUCKETS:
                    expr = dialect.date_bucket(sa_col, bucket)
                    date_groups[fn] = bucket
                    fieldtype = "Data"
                    select_cols.append(expr.label(fn))
                else:
                    expr = sa_col
                    select_cols.append(sa_col.label(fn))
                group_by_cols.append(expr)
                group_fields.append(fn)
            else:
                expr = sa_col
                select_cols.append(sa_col.label(fn))
            order_exprs[fn] = expr
            column = {"fieldname": fn, "label": label, "fieldtype": fieldtype}
            if col_def.get("total") and fn not in group_fields:
                column["total"] = True  # the "Total" row sums it (screen and XLSX)
            if fieldtype == "Rating":  # the scale its stars are drawn on
                column["max_value"] = next(
                    (f.max_value for f in dt.fields if f.fieldname == fn), None
                )
            result_columns.append(column)

        if not select_cols:
            return {"columns": [], "data": [], "meta": {"rows": 0, "time_ms": 0}}

        stmt = select(*select_cols).select_from(source.from_)

        # Apply filters - operator-aware, same vocabulary as list views:
        # ``field__gte`` / ``__like`` / ``__ne`` / … ; a bare ``field`` means
        # equality. Empty values are dropped so an untouched filter is a no-op.

        # ``field__child_of`` is not a grunt.db operator - expanded to the
        # subtree (``field__in=…``) first, as list queries do.

        async def add_filters(filter_dict: dict[str, Any]) -> None:
            nonlocal stmt
            # A field the viewer may not read is skipped (a shared report still
            # runs for them, and tells nothing about it); an unknown one is a 422.
            filter_dict = {
                k: v for k, v in filter_dict.items() if _filter_field(k) not in source.withheld
            }
            if any(k.endswith("__child_of") for k in filter_dict):
                filter_dict = await expand_child_of_filters(session, dt.doc, filter_dict)
            stmt = await where(
                stmt, filter_expr(filter_dict, source.c.keys(), dt, user=user), source, dt.name
            )

        await add_filters(filters)

        for condition in conditions:
            await add_filters(condition)

        # Row-level security

        stmt = await where(stmt, await read_predicate(user, dt), table, dt.name)

        if group_by_cols:
            stmt = stmt.group_by(*group_by_cols)

        # Sort by any result column; a grouped report defaults to its groups.
        sort_by = report.get("sort_by")
        descending = (report.get("sort_order") or "asc").lower() == "desc"
        if sort_by in order_exprs:
            expr = order_exprs[sort_by]
            stmt = stmt.order_by(*dialect.sort(expr, descending=descending))
        elif group_by_cols:
            stmt = stmt.order_by(*group_by_cols)

        # "Top N": the report's own limit, never above the hard cap.
        row_limit = int(report.get("row_limit") or 0)
        stmt = stmt.limit(min(row_limit, 10_000) if row_limit > 0 else 10_000)

        start = time.time()
        db_result = await session.execute(stmt)
        keys = list(db_result.keys())
        rows = [dict(zip(keys, row, strict=False)) for row in db_result.fetchall()]
        elapsed = int((time.time() - start) * 1000)

        meta: dict[str, Any] = {"rows": len(rows), "time_ms": elapsed}
        drill_keys = set(group_fields) | {split_key(k)[0] for c in conditions for k in c}
        if group_by_cols and not drill_keys & (source.joined | computed.keys()):
            # (A list can't filter through a Link or by a computed column -
            # no drill-down then.)
            # Each result row summarises the documents sharing these group
            # values - the client can open them as a filtered list. Date groups
            # are periods (the client turns the label into a date range), and
            # the report's own conditions narrow that list too.
            meta["drilldown"] = {
                "doctype": doctype,
                "group_by": group_fields,
                "date_groups": date_groups,
                "conditions": {k: v for c in conditions for k, v in c.items()},
            }

        return {"columns": result_columns, "data": rows, "meta": meta}

    # Excel export

    async def export_excel(self, result: dict, report_name: str) -> bytes:
        try:
            from io import BytesIO

            import openpyxl
            from openpyxl.styles import Font
        except ImportError as e:
            raise HTTPException(status_code=500, detail=_("openpyxl is not installed")) from e

        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = report_name[:31]

        columns = result.get("columns", [])
        data = result.get("data", [])

        # Header row
        for ci, col in enumerate(columns, 1):
            cell = ws.cell(row=1, column=ci, value=col.get("label", col["fieldname"]))
            cell.font = Font(bold=True)

        # Data rows

        for ri, row in enumerate(data, 2):
            for ci, col in enumerate(columns, 1):
                cell_value = row.get(col["fieldname"])
                if isinstance(cell_value, str):
                    cell_value = escape_formula(cell_value)
                ws.cell(row=ri, column=ci, value=cell_value)

        # Totals row - sum every column flagged with `total: true`.
        total_fields = {c["fieldname"] for c in columns if c.get("total")}
        if total_fields and data:
            tr = len(data) + 2
            for ci, col in enumerate(columns, 1):
                fn = col["fieldname"]
                if fn in total_fields:
                    value: Any = sum(row.get(fn) or 0 for row in data)
                elif ci == 1:
                    value = _("Total")
                else:
                    continue
                cell = ws.cell(row=tr, column=ci, value=value)
                cell.font = Font(bold=True)

        # Auto-width
        for col in ws.columns:
            max_len = max((len(str(cell.value or "")) for cell in col), default=0)
            ws.column_dimensions[cast(Cell, col[0]).column_letter].width = min(max_len + 2, 50)

        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()


report_engine = ReportEngine()
