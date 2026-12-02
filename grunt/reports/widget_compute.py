"""Per-widget-type data computation for Dashboard/Page widgets.

Each function here backs one `WidgetType.compute()` (see the `<Type>.py`
files under `frontend/src/components/dashboard/widgets/`) - kept in one
importable module, rather than duplicated across those dynamically-loaded
plugin files, since several widget types share a computation (gauge reuses
`_widget_metric`, chart_bar reuses `_widget_chart`).

Every query runs as the viewer: ``grunt.aggregate`` / ``grunt.get_list`` /
``grunt.count(respect_permissions=True)`` apply read permission, row-level
``match`` rules and permission-hidden fields, so a dashboard never shows
numbers about rows its viewer could not open.
"""

import json
import sys
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException

from grunt.activity import attach_titles, attach_user_names, feed_hidden_doctypes
from grunt.auth.current import acting_user
from grunt.document.meta import Meta
from grunt.local import require_session
from grunt.log import log
from grunt.reports.doctypes.Report.report import Report
from grunt.reports.engine import report_engine
lazy from grunt.document.api import documents
lazy from grunt.document.titles import resolve_reference_titles


def _log_widget_failed(doctype_name: str, widget_type: str) -> None:
    # A widget over a field the viewer may not see (permission-hidden) simply
    # stays empty for them - that is not a failure worth a warning.
    exc = sys.exc_info()[1]
    if isinstance(exc, HTTPException) and exc.status_code == 403:
        log.debug("dashboard.widget_forbidden", doctype=doctype_name, widget_type=widget_type)
        return
    log.warning(
        "dashboard.widget_failed",
        doctype=doctype_name,
        widget_type=widget_type,
        exc_info=True,
    )


def _bound(dt: Any, date_field: str, when: datetime, *, upper: bool = False) -> str:
    """A date-range bound for ``date_field`` in the form its list filter input edits.

    Date -> ``YYYY-MM-DD`` (the query only compares the date part anyway),
    Datetime -> ``YYYY-MM-DDTHH:MM`` - so a widget's drill-down filters show up
    in the list's filter bar instead of an unparseable ISO timestamp. An
    ``upper`` bound rounds up to the minute, so rows from the current minute
    stay in range.
    """
    field = Meta(dt).get_field(date_field) if dt is not None else None
    if field is not None and field.fieldtype == "Date":
        return when.date().isoformat()
    if upper and (when.second or when.microsecond):
        when += timedelta(minutes=1)
    return when.strftime("%Y-%m-%dT%H:%M")


def _agg_expr(widget: Any) -> str:
    """``aggregation`` + ``field`` of a widget → an aggregate expression.

    ``count`` (the default, or any aggregation without a ``field``) counts rows;
    ``sum``/``avg``/``min``/``max`` aggregate the numeric ``field``.
    """
    agg = widget.get("aggregation") or "count"
    field = widget.get("field")
    return f"{agg}({field})" if agg != "count" and field else "count"


def _as_number(value: Any) -> float:
    """Best-effort numeric coercion for report cell values."""
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(str(value))
    except TypeError, ValueError:
        return 0.0


async def _widget_report_series(widget: Any) -> Any:
    """Chart data sourced from a saved Report instead of a doctype aggregate.

    Runs the report and reshapes its rows into the ``{labels, values}`` /
    ``{labels, groups}`` payload the chart/donut renderers already consume,
    using the report's own ``chart_config`` (``label_field`` / ``value_fields``)
    or, absent that, the first column as labels and the second as values.
    """
    report_name = widget.get("report") or ""
    try:
        user = acting_user()
        session = require_session()

        cfg_rows = await Report.get_list(
            filters={"report_name": report_name}, fields=["chart_config"], limit=1
        )
        cfg = cfg_rows[0].get("chart_config") if cfg_rows else None
        if isinstance(cfg, str):
            cfg = json.loads(cfg or "{}")
        cfg = cfg or {}

        result = await report_engine.run(report_name, {}, user.name, session)
        rows = result.get("data") or []
        col_names = [c["fieldname"] for c in result.get("columns") or []]

        label_field = cfg.get("label_field") or (col_names[0] if col_names else None)
        value_fields = list(cfg.get("value_fields") or [])
        if not value_fields:
            value_fields = [c for c in col_names if c != label_field][:1]
        if not label_field or not value_fields:
            return {"labels": [], "values": []}

        labels = [str(r.get(label_field, "—")) for r in rows]
        if len(value_fields) > 1:
            groups = {vf: [_as_number(r.get(vf)) for r in rows] for vf in value_fields}
            return {"labels": labels, "groups": groups}
        return {"labels": labels, "values": [_as_number(r.get(value_fields[0])) for r in rows]}
    except Exception:
        _log_widget_failed(report_name, "report_chart")
        return {"labels": [], "values": []}


async def _widget_metric(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """metric/gauge - a single aggregated value, optionally with a trend vs the prior period."""
    agg = widget.get("aggregation") or "count"
    field = widget.get("field") or "*"
    date_field = widget.get("date_field")
    filters = dict(base_filters)
    prev_filters = dict(base_filters)
    if date_field:
        filters[f"{date_field}__gte"] = _bound(dt, date_field, since)
        prev_filters[f"{date_field}__gte"] = _bound(dt, date_field, since - timedelta(days=days))
        prev_filters[f"{date_field}__lt"] = _bound(dt, date_field, since)

    agg_expr = f"{agg}({field})" if agg != "count" else "count"
    try:
        curr_data = await documents.aggregate(
            doctype_name, filters=filters if filters else None, aggregations={"val": agg_expr}
        )
        val = curr_data[0].get("val") or 0
        if not date_field:
            # `filters` = exactly what the value was counted over, so the card can
            # drill down into the same rows of the list view.
            return {"value": val, "trend": None, "filters": filters}
        prev_data = await documents.aggregate(
            doctype_name, filters=prev_filters, aggregations={"val": agg_expr}
        )
        prev_val = prev_data[0].get("val") or 0
        trend = round((val - prev_val) / prev_val * 100, 1) if prev_val else None
        # `previous` lets the card compare even when there is no percentage (0 before).
        return {"value": val, "trend": trend, "previous": prev_val, "filters": filters}
    except Exception:
        _log_widget_failed(doctype_name, widget.get("widget_type") or "metric")
        return {"value": 0, "trend": None}


async def _group_titles(dt: Any, group_by: str, values: Any) -> dict[str, str]:
    """``raw group value -> label`` when *group_by* names a record - a Link
    field, or an audit column (a user id, #357); empty for anything else."""
    target = "User" if group_by in ("owner", "modified_by") else None
    if target is None:
        field = next((f for f in dt.fields if f.fieldname == group_by), None)
        if field is not None and field.has_trait("link") and field.options:
            target = field.options
    keys = {str(v) for v in values if v not in (None, "")}
    if not target or not keys:
        return {}
    titles = await resolve_reference_titles([(target, k) for k in keys])
    return {k: titles.get((target, k), k) for k in keys}


async def _group_labels(dt: Any, group_by: str, values: list[Any]) -> dict[str, str]:
    """``str(raw group value) -> label`` for a chart legend: a record's title
    (:func:`_group_titles`), made unique - records sharing a title (two people
    with one name) get their value appended, the first keeps the bare title."""
    titles = await _group_titles(dt, group_by, values)
    labels: dict[str, str] = {}
    for raw in (str(v) for v in values):
        label = titles.get(raw, raw)
        if label in labels.values():
            label = f"{label} ({raw})"
        labels[raw] = label
    return labels


async def _widget_chart(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """chart_area/chart_bar - a time series, optionally split into groups.

    Counts documents per day, or - with ``aggregation`` + ``field`` - sums
    (averages, ...) that field per day.
    """
    date_field = widget.get("date_field")
    if not date_field:
        return {"labels": [], "values": []}
    group_by = widget.get("group_by") or ""
    date_expr = f"date({date_field})"
    agg_expr = _agg_expr(widget)
    try:
        filters = {
            **base_filters,
            f"{date_field}__gte": _bound(dt, date_field, since),
            f"{date_field}__lte": _bound(dt, date_field, until, upper=True),
        }
        if group_by:
            rows = await documents.aggregate(
                doctype_name,
                filters=filters,
                group_by=[date_expr, group_by],
                aggregations={"cnt": agg_expr},
                order_by=date_expr,
                order="asc",
            )
            # collect all labels (dates) and all group values
            all_labels: list[str] = sorted({str(r.get(date_expr)) for r in rows})
            group_values: list[str] = sorted(
                {str(r.get(group_by)) for r in rows if r.get(group_by) is not None}
            )
            # build lookup: (date, group) -> count / aggregated value
            lookup: dict[tuple[str, str], float] = {
                (str(r.get(date_expr)), str(r.get(group_by))): _as_number(r.get("cnt") or 0)
                for r in rows
            }
            labels = await _group_labels(dt, group_by, group_values)
            groups = {
                labels[gv]: [lookup.get((lbl, gv), 0) for lbl in all_labels] for gv in group_values
            }
            return {"labels": all_labels, "groups": groups, "filters": filters}
        else:
            rows = await documents.aggregate(
                doctype_name,
                filters=filters,
                group_by=date_expr,
                aggregations={"cnt": agg_expr},
                order_by=date_expr,
                order="asc",
            )
            return {
                "labels": [str(r.get(date_expr)) for r in rows],
                "values": [_as_number(r.get("cnt") or 0) for r in rows],
                "filters": filters,
            }
    except Exception:
        _log_widget_failed(doctype_name, widget.get("widget_type") or "chart")
        return {"labels": [], "values": []}


async def _widget_donut(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """donut - top N groups by count (or by ``aggregation`` of ``field``)."""
    group_by = widget.get("group_by")
    if not group_by:
        return {"labels": [], "values": []}
    try:
        rows = await documents.aggregate(
            doctype_name,
            filters=base_filters or None,
            group_by=group_by,
            aggregations={"cnt": _agg_expr(widget)},
            order_by="cnt",
            order="desc",
            limit=8,
        )
        labels = await _group_labels(dt, group_by, [r.get(group_by) for r in rows])
        return {
            "labels": [labels[str(r.get(group_by))] for r in rows],
            "values": [_as_number(r.get("cnt") or 0) for r in rows],
            # Raw group values (labels stringify NULL) + base filters, for drill-down.
            "keys": [r.get(group_by) for r in rows],
            "filters": base_filters,
        }
    except Exception:
        _log_widget_failed(doctype_name, "donut")
        return {"labels": [], "values": []}


async def _widget_list(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """list - documents in ``sort_by`` order (most recently modified by default).

    ``date_field`` picks the date shown next to each row (``modified_at`` by
    default); when it is the DocType's ``calendar_date_field``, the row shows the
    span up to ``calendar_end_date_field``. ``row_limit`` - rows (default 8).
    """
    date_field = widget.get("date_field") or "modified_at"
    end_field = dt.calendar_end_date_field if date_field == dt.calendar_date_field else None
    try:
        items = await documents.get_list(
            doctype_name,
            filters=base_filters or None,
            order_by=widget.get("sort_by") or "modified_at",
            order="asc" if widget.get("sort_order") == "asc" else "desc",
            limit=min(max(int(widget.get("row_limit") or 8), 1), 50),
            include_total=False,
        )
        return {
            "items": items,
            "title_field": dt.title_field,
            "date_field": date_field,
            "end_date_field": end_field,
        }
    except Exception:
        _log_widget_failed(doctype_name, "list")
        return {"items": [], "title_field": None}


async def _widget_shortcut(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """shortcut - a bare document count (always 1 for a singleton)."""
    try:
        if dt.is_singleton:
            return {"count": 1}
        count = await documents.count(
            doctype_name, filters=base_filters or None, respect_permissions=True
        )
        return {"count": count}
    except Exception:
        _log_widget_failed(doctype_name, "shortcut")
        return None


async def _widget_calendar(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """calendar - document counts per calendar day, for the requested range."""
    date_field = widget.get("date_field")
    if not date_field:
        return {"days": {}}
    try:
        group_by_expr = f"date({date_field})"
        filters = {
            **base_filters,
            f"{date_field}__gte": _bound(dt, date_field, since),
            f"{date_field}__lte": _bound(dt, date_field, until, upper=True),
        }
        rows = await documents.aggregate(
            doctype_name, filters=filters, group_by=group_by_expr, aggregations={"cnt": "count"}
        )
        return {"days": {str(r.get(group_by_expr)): r.get("cnt") for r in rows}}
    except Exception:
        _log_widget_failed(doctype_name, "calendar")
        return {"days": {}}


async def _widget_heatmap(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """heatmap - document counts per calendar day, since the range start (no upper bound)."""
    date_field = widget.get("date_field")
    if not date_field:
        return {"entries": []}
    try:
        group_by_expr = f"date({date_field})"
        filters = {**base_filters, f"{date_field}__gte": _bound(dt, date_field, since)}
        rows = await documents.aggregate(
            doctype_name,
            filters=filters,
            group_by=group_by_expr,
            aggregations={"cnt": "count"},
            order_by=group_by_expr,
            order="asc",
        )
        return {
            "entries": [{"date": str(r.get(group_by_expr)), "count": r.get("cnt")} for r in rows],
            "filters": filters,
        }
    except Exception:
        _log_widget_failed(doctype_name, "heatmap")
        return {"entries": []}


async def _widget_funnel(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """funnel - group counts, ordered by a Select field's declared option order if available."""
    group_by = widget.get("group_by")
    if not group_by:
        return {"stages": []}
    try:
        from grunt.document.meta import Meta

        field_def = Meta(dt).get_field(group_by)
        ordered_options = []
        if field_def and field_def.options:
            ordered_options = [o for o in field_def.options.split("\n") if o.strip()]
        filters = dict(base_filters)
        date_field = widget.get("date_field")
        if date_field:
            filters[f"{date_field}__gte"] = _bound(dt, date_field, since)
        rows = await documents.aggregate(
            doctype_name,
            filters=filters if filters else None,
            group_by=group_by,
            aggregations={"cnt": "count"},
        )
        counts = {r.get(group_by): r.get("cnt") for r in rows}
        if ordered_options:
            stages = [{"label": o, "key": o, "count": counts.get(o, 0)} for o in ordered_options]
        else:
            stages = [
                {"label": str(k), "key": k, "count": v}
                for k, v in sorted(counts.items(), key=lambda x: -(x[1] or 0))
            ]
        return {"stages": stages, "filters": filters}
    except Exception:
        _log_widget_failed(doctype_name, "funnel")
        return {"stages": []}


async def _widget_table(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """table - group aggregation rows (label + aggregated value), sorted descending."""
    group_by = widget.get("group_by")
    if not group_by:
        return {"rows": []}
    try:
        from grunt.document.meta import Meta

        agg = widget.get("aggregation") or "count"
        value_field = widget.get("field")
        agg_expr = _agg_expr(widget)
        filters = dict(base_filters)
        date_field = widget.get("date_field")
        if date_field:
            filters[f"{date_field}__gte"] = _bound(dt, date_field, since)
            filters[f"{date_field}__lte"] = _bound(dt, date_field, until, upper=True)
        rows = await documents.aggregate(
            doctype_name,
            filters=filters if filters else None,
            group_by=group_by,
            # _doc/_n let the widget open the document itself when rows are
            # grouped by the document's own title and the group is one row.
            aggregations={"value": agg_expr, "_doc": "min(name)", "_n": "count"},
            order_by="value",
            order="desc",
            limit=min(max(int(widget.get("row_limit") or 20), 1), 100),
        )
        meta = Meta(dt)
        group_field = meta.get_field(group_by)
        by_title = group_by in ("name", dt.title_field)
        return {
            "rows": [
                {
                    "label": str(r.get(group_by)) if r.get(group_by) is not None else "—",
                    "value": round(float(r.get("value") or 0), 2),
                    "key": r.get(group_by),
                    "doc": r.get("_doc") if by_title and r.get("_n") == 1 else None,
                }
                for r in rows
            ],
            "aggregation": agg,
            "field": value_field,
            "group_label": getattr(group_field, "label", None),
            # A sum/avg/... column is headed by the field it aggregates ("Views", not "Sum").
            "value_label": getattr(meta.get_field(value_field), "label", None)
            if agg != "count" and value_field
            else None,
            "link_doctype": group_field.options
            if group_field and group_field.has_trait("link")
            else None,
            "filters": filters,
        }
    except Exception:
        _log_widget_failed(doctype_name, "table")
        return {"rows": []}


async def _widget_activity(widget, dt, doctype_name, since, until, days, base_filters) -> Any:
    """activity - recent ActivityLog entries, optionally scoped to one doctype."""
    try:
        filters = dict(base_filters)
        if doctype_name:
            filters["ref_doctype"] = doctype_name
        else:
            filters["ref_doctype__nin"] = sorted(await feed_hidden_doctypes())
        limit = min(max(int(widget.get("row_limit") or 8), 1), 50)
        rows = await documents.get_list(
            "ActivityLog", filters=filters, order_by="created_at", order="desc", limit=limit * 5
        )
        # A save and its workflow move land as separate entries back to back -
        # one user's consecutive entries on one document read as a single item
        # (the latest) listing all its actions.
        items: list[dict[str, Any]] = []
        for row in rows:
            last = items[-1] if items else None
            key = (row.get("user"), row.get("ref_doctype"), row.get("doc_id"))
            if last and key == (last.get("user"), last.get("ref_doctype"), last.get("doc_id")):
                if row.get("action") not in last["actions"]:
                    last["actions"].append(row.get("action"))
                continue
            if len(items) == limit:
                break
            items.append({**row, "actions": [row.get("action")]})
        await attach_titles(items)
        await attach_user_names(items)
        return {"items": items}
    except Exception:
        _log_widget_failed(doctype_name, "activity")
        return {"items": []}
