"""Tests for dashboard widget computation (api/v1/dashboard.py).

No prior coverage existed for this module before _compute_widget_data's
10-branch if/elif chain was split into a widget_type -> handler dispatch
table. These tests exercise a representative widget type per handler family
plus the get_page_data entry point end-to-end.
"""

import re

import pytest

WIDGET_SOURCE_DOCTYPE = {
    "name": "WidgetSourceItem",
    "label": "Widget Source Item",
    "module": "core",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {
            "fieldname": "status",
            "label": "Status",
            "fieldtype": "Select",
            "options": "Draft\nActive\nArchived",
        },
        {"fieldname": "amount", "label": "Amount", "fieldtype": "Int"},
    ],
}


@pytest.fixture
async def widget_source(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**WIDGET_SOURCE_DOCTYPE, "__is_new": True})
    await ctx.new_doc("WidgetSourceItem", {"title": "A", "status": "Active", "amount": 10})
    await ctx.new_doc("WidgetSourceItem", {"title": "B", "status": "Active", "amount": 20})
    await ctx.new_doc("WidgetSourceItem", {"title": "C", "status": "Draft", "amount": 5})
    await ctx.db._session().commit()


def _widget(widget_type: str, **kwargs) -> dict:
    return {
        "name": f"w-{widget_type}",
        "widget_type": widget_type,
        "ref_doctype": "WidgetSourceItem",
        "period": "last_month",
        **kwargs,
    }


@pytest.mark.asyncio
async def test_metric_widget_counts_all_rows(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("metric", aggregation="count"))
    assert result["value"] == 3


@pytest.mark.asyncio
async def test_metric_widget_sums_a_field(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("metric", aggregation="sum", field="amount"))
    assert result["value"] == 35


@pytest.mark.asyncio
async def test_metric_widget_returns_drilldown_filters(ctx, widget_source):
    """The card drills down into the list with the filters the value was counted over."""
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(
        _widget("metric", filters={"status": "Active"}, date_field="created_at")
    )
    assert result["value"] == 2
    assert result["filters"]["status"] == "Active"
    # Datetime bound in the list filter input's own format (no seconds / tz).
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", result["filters"]["created_at__gte"])


@pytest.mark.asyncio
async def test_donut_widget_groups_by_field(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("donut", group_by="status"))
    assert dict(zip(result["labels"], result["values"], strict=True)) == {
        "Active": 2,
        "Draft": 1,
    }
    # Raw group values + base filters let a segment click open the filtered list.
    assert result["keys"] == result["labels"]
    assert result["filters"] == {}


@pytest.mark.asyncio
async def test_funnel_and_chart_return_drilldown_data(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    funnel = await _compute_widget_data(_widget("funnel", group_by="status"))
    assert {s["key"]: s["count"] for s in funnel["stages"]}["Active"] == 2
    assert funnel["filters"] == {}

    chart = await _compute_widget_data(
        _widget("chart_bar", date_field="created_at", filters={"status": "Active"})
    )
    assert sum(chart["values"]) == 2
    assert chart["filters"]["status"] == "Active"
    assert {"created_at__gte", "created_at__lte"} <= chart["filters"].keys()


@pytest.mark.asyncio
async def test_list_widget_returns_items_and_title_field(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("list"))
    assert len(result["items"]) == 3
    assert "title_field" in result
    assert result["date_field"] == "modified_at"
    assert result["end_date_field"] is None


@pytest.mark.asyncio
async def test_list_widget_sorts_limits_and_picks_date_field(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(
        _widget("list", sort_by="amount", sort_order="asc", row_limit=2, date_field="created_at")
    )
    assert [r["title"] for r in result["items"]] == ["C", "A"]
    assert result["date_field"] == "created_at"

    result = await _compute_widget_data(_widget("list", sort_by="amount"))
    assert [r["title"] for r in result["items"]] == ["B", "A", "C"]


@pytest.mark.asyncio
async def test_list_widget_shows_calendar_span(ctx):
    from grunt.api.v1.dashboard import _compute_widget_data
    from grunt.api.v1.meta import save_doctype

    await save_doctype(
        doctype_data={
            "name": "WidgetSpanItem",
            "label": "Widget Span Item",
            "module": "core",
            "calendar_date_field": "from_date",
            "calendar_end_date_field": "to_date",
            "fields": [
                {"fieldname": "from_date", "label": "From", "fieldtype": "Date"},
                {"fieldname": "to_date", "label": "To", "fieldtype": "Date"},
            ],
            "__is_new": True,
        }
    )
    await ctx.new_doc("WidgetSpanItem", {"from_date": "2026-11-20", "to_date": "2026-11-24"})
    await ctx.new_doc("WidgetSpanItem", {"from_date": "2026-11-16", "to_date": "2026-11-20"})
    await ctx.db._session().commit()

    widget = {**_widget("list", sort_by="from_date", sort_order="asc", date_field="from_date")}
    widget["ref_doctype"] = "WidgetSpanItem"
    result = await _compute_widget_data(widget)
    assert [str(r["from_date"])[:10] for r in result["items"]] == ["2026-11-16", "2026-11-20"]
    assert result["end_date_field"] == "to_date"


@pytest.mark.asyncio
async def test_list_widget_unknown_sort_field_is_empty(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("list", sort_by="no_such_field"))
    assert result["items"] == []


@pytest.mark.asyncio
async def test_shortcut_widget_counts_documents(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("shortcut"))
    assert result["count"] == 3


@pytest.mark.asyncio
async def test_table_widget_groups_and_sums(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(
        _widget("table", group_by="status", aggregation="sum", field="amount")
    )
    rows = {r["label"]: r["value"] for r in result["rows"]}
    assert rows == {"Active": 30.0, "Draft": 5.0}


@pytest.mark.asyncio
async def test_all_time_period_has_no_lower_bound(ctx, widget_source):
    """0 days means "all time" - not an empty range starting now."""
    from grunt.api.v1.dashboard import _compute_widget_data

    for period in ("all", "all_time"):
        result = await _compute_widget_data(
            _widget(
                "table",
                group_by="status",
                aggregation="sum",
                field="amount",
                date_field="created_at",
                period=period,
            )
        )
        rows = {r["label"]: r["value"] for r in result["rows"]}
        assert rows == {"Active": 30.0, "Draft": 5.0}


@pytest.mark.asyncio
async def test_unknown_widget_type_returns_none(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("not_a_real_widget_type"))
    assert result is None


@pytest.mark.asyncio
async def test_chart_widget_sourced_from_report(ctx, widget_source):
    """A chart_bar widget with `report` set draws its series from that report."""
    from grunt.api.v1.dashboard import _compute_widget_data

    await ctx.new_doc(
        "Report",
        {
            "report_name": "Widget Src By Status",
            "report_type": "List",
            "ref_doctype": "WidgetSourceItem",
            "columns": [
                {"fieldname": "status", "label": "Status"},
                {
                    "fieldname": "amount",
                    "label": "Amount",
                    "aggregation": "sum",
                    "fieldtype": "Int",
                },
            ],
            "chart_config": {"type": "bar", "label_field": "status", "value_fields": ["amount"]},
        },
    )
    await ctx.db._session().commit()

    result = await _compute_widget_data(
        _widget("chart_bar", doctype="", report="Widget Src By Status")
    )
    series = dict(zip(result["labels"], result["values"], strict=True))
    assert series == {"Active": 30.0, "Draft": 5.0}


@pytest.mark.asyncio
async def test_report_sourced_widget_missing_report_is_empty(ctx, widget_source):
    from grunt.api.v1.dashboard import _compute_widget_data

    result = await _compute_widget_data(_widget("donut", doctype="", report="No Such Report"))
    assert result == {"labels": [], "values": []}


@pytest.mark.asyncio
async def test_get_page_data_computes_all_widgets_by_name(ctx, widget_source):
    from grunt.api.v1.dashboard import get_page_data

    await ctx.new_doc(
        "Page",
        {
            "name": "Test Page",
            "label": "Test Page",
            "is_published": True,
            "widgets": [
                {"widget_type": "metric", "ref_doctype": "WidgetSourceItem"},
                {"widget_type": "shortcut", "ref_doctype": "WidgetSourceItem"},
            ],
        },
    )
    await ctx.db._session().commit()

    result = await get_page_data("Test Page")
    # Child-row names are framework-assigned — key on computed content instead.
    values = sorted(result.values(), key=str)
    assert {"value": 3, "trend": None, "filters": {}} in values
    assert {"count": 3} in values


@pytest.mark.asyncio
async def test_get_page_widget_data_overrides_period(ctx, widget_source):
    from grunt.api.v1.dashboard import get_page_data, get_page_widget_data
    from grunt.errors import ApplicationError

    await ctx.new_doc(
        "Page",
        {
            "name": "Period Page",
            "label": "Period Page",
            "is_published": True,
            "widgets": [
                {
                    "widget_type": "table",
                    "ref_doctype": "WidgetSourceItem",
                    "group_by": "status",
                    "date_field": "created_at",
                    "period": "7d",
                    "period_switch": 1,
                },
            ],
        },
    )
    await ctx.db._session().commit()

    [widget_name] = (await get_page_data("Period Page")).keys()
    result = await get_page_widget_data("Period Page", widget_name, period="all")
    assert result["filters"]["created_at__gte"].startswith("1970-01-01")
    assert {r["label"]: r["value"] for r in result["rows"]} == {"Active": 2.0, "Draft": 1.0}

    # An unknown period keeps the configured one.
    result = await get_page_widget_data("Period Page", widget_name, period="bogus")
    assert not result["filters"]["created_at__gte"].startswith("1970")

    with pytest.raises(ApplicationError):
        await get_page_widget_data("Period Page", "no-such-widget")


@pytest.mark.asyncio
async def test_get_page_data_not_found_raises(ctx, widget_source):
    from grunt.api.v1.dashboard import get_page_data
    from grunt.errors import ApplicationError

    with pytest.raises(ApplicationError):
        await get_page_data("does-not-exist")


TREE_NODE_DOCTYPE = {
    "name": "WidgetTreeNode",
    "label": "Widget Tree Node",
    "module": "core",
    "is_tree": True,
    "tree_parent_field": "parent_node",
    "tree_title_field": "title",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {
            "fieldname": "parent_node",
            "label": "Parent",
            "fieldtype": "Link",
            "options": "WidgetTreeNode",
        },
    ],
}

TREE_ITEM_DOCTYPE = {
    "name": "WidgetTreeItem",
    "label": "Widget Tree Item",
    "module": "core",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {"fieldname": "node", "label": "Node", "fieldtype": "Link", "options": "WidgetTreeNode"},
    ],
}


@pytest.mark.asyncio
async def test_metric_widget_expands_child_of_filter(ctx):
    """`field__child_of` counts the whole subtree (grunt.db alone would drop it),
    while drill-down keeps the original child_of for the list URL."""
    from grunt.api.v1.dashboard import _compute_widget_data
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**TREE_NODE_DOCTYPE, "__is_new": True})
    await save_doctype(doctype_data={**TREE_ITEM_DOCTYPE, "__is_new": True})
    root = await ctx.new_doc("WidgetTreeNode", {"title": "A"})
    child = await ctx.new_doc("WidgetTreeNode", {"title": "B", "parent_node": root["name"]})
    other = await ctx.new_doc("WidgetTreeNode", {"title": "C"})
    for title, node in (("in A", root), ("in B", child), ("in C", other)):
        await ctx.new_doc("WidgetTreeItem", {"title": title, "node": node["name"]})
    await ctx.db._session().commit()

    result = await _compute_widget_data(
        {
            "name": "w-tree",
            "widget_type": "metric",
            "ref_doctype": "WidgetTreeItem",
            "aggregation": "count",
            "filters": {"node__child_of": root["name"]},
        }
    )
    assert result["value"] == 2
    assert result["filters"] == {"node__child_of": root["name"]}


@pytest.mark.asyncio
async def test_activity_widget_merges_consecutive_entries_on_one_doc(monkeypatch):
    """A save and its workflow move are one feed item; the limit counts items."""
    from grunt.reports import widget_compute

    def entry(i: int, doc: str, action: str, user: str = "u1") -> dict:
        return {
            "name": f"a{i}",
            "ref_doctype": "Page",
            "doc_id": doc,
            "user": user,
            "action": action,
        }

    rows = [
        entry(1, "p1", "workflow"),
        entry(2, "p1", "update"),
        entry(3, "p1", "workflow"),
        entry(4, "p1", "update", user="u2"),
        entry(5, "p2", "create"),
        entry(6, "p3", "update"),
    ]

    async def fake_get_list(*_a, **_kw):
        return rows

    async def noop(_items):
        return None

    from grunt.document.api import documents

    monkeypatch.setattr(documents, "get_list", fake_get_list)
    monkeypatch.setattr(widget_compute, "attach_titles", noop)
    monkeypatch.setattr(widget_compute, "attach_user_names", noop)

    result = await widget_compute._widget_activity(
        {"row_limit": 3}, None, "Page", None, None, 0, {}
    )
    items = result["items"]
    assert [(i["doc_id"], i["user"], i["actions"]) for i in items] == [
        ("p1", "u1", ["workflow", "update"]),
        ("p1", "u2", ["update"]),
        ("p2", "u1", ["create"]),
    ]


@pytest.mark.asyncio
async def test_child_of_in_a_filter_group_covers_the_subtree(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**TREE_NODE_DOCTYPE, "__is_new": True})
    await save_doctype(doctype_data={**TREE_ITEM_DOCTYPE, "__is_new": True})
    root = await ctx.new_doc("WidgetTreeNode", {"title": "A"})
    child = await ctx.new_doc("WidgetTreeNode", {"title": "B", "parent_node": root["name"]})
    other = await ctx.new_doc("WidgetTreeNode", {"title": "C"})
    for title, node in (("in A", root), ("in B", child), ("in C", other), ("also C", other)):
        await ctx.new_doc("WidgetTreeItem", {"title": title, "node": node["name"]})

    rows = await ctx.get_list(
        "WidgetTreeItem",
        filters={"$or": [{"node__child_of": root["name"]}, {"title": "in C"}]},
        fields=["title"],
    )
    assert {r["title"] for r in rows} == {"in A", "in B", "in C"}
