"""Computed columns of a List report: an arithmetic expression over the fields,
parsed (never evaluated as Python) and compiled to SQL - so it sorts, filters,
groups and aggregates like a stored field."""

import pytest

from grunt.api.v1.meta import save_doctype
from grunt.errors import APIError
from grunt.reports.engine import report_engine
from grunt.reports.expressions import ExpressionError, fields_of, parse
from tests.support import acting_as, make_user

ORDER = {
    "name": "CcOrder",
    "label": "Cc Order",
    "module": "core",
    "autoname": "prompt",
    "fields": [
        {"fieldname": "status", "label": "Status", "fieldtype": "Data"},
        {"fieldname": "qty", "label": "Qty", "fieldtype": "Int"},
        {"fieldname": "delivered", "label": "Delivered", "fieldtype": "Int"},
        {"fieldname": "price", "label": "Price", "fieldtype": "Float"},
        {"fieldname": "cost", "label": "Cost", "fieldtype": "Float"},
        {"fieldname": "ordered_on", "label": "Ordered", "fieldtype": "Date"},
        {"fieldname": "shipped_on", "label": "Shipped", "fieldtype": "Date"},
    ],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create"]},
        {"role": "Seller", "actions": ["read"], "hidden_fields": ["cost"]},
    ],
}

# name: (status, qty, delivered, price, cost, ordered_on, shipped_on)
ORDERS = {
    "O1": ("Open", 10, 4, 50.0, 40.0, "2026-09-01", "2026-09-04"),
    "O2": ("Open", 7, None, 20.0, 15.0, "2026-09-02", None),
    "O3": ("Done", 3, 3, 0.0, 1.0, "2026-09-10", "2026-09-20"),
}


@pytest.fixture
async def orders(ctx):
    await save_doctype(doctype_data={**ORDER, "__is_new": True})
    for name, row in ORDERS.items():
        values = dict(zip(("status", "qty", "delivered", "price", "cost"), row[:5], strict=True))
        values |= {"ordered_on": row[5], "shipped_on": row[6]}
        await ctx.new_doc("CcOrder", {"name": name, **values})
    await ctx.db._session().commit()


def _col(fieldname, **kw):
    return {"fieldname": fieldname, "label": fieldname, **kw}


async def _run(ctx, user=None, filters=None, **report):
    user = user or ctx.get_user()
    with acting_as(user):
        return await report_engine._run_list_report(
            "CcOrder", report, filters or {}, user.name, ctx.db._session()
        )


def _by_name(result, column):
    return {r["name"]: r[column] for r in result["data"]}


# Parsing


@pytest.mark.parametrize(
    ("expression", "fields"),
    [
        ("qty - delivered", {"qty", "delivered"}),
        ("round((price - cost) / price * 100, 1)", {"price", "cost"}),
        ("coalesce(delivered, 0) + -qty", {"delivered", "qty"}),
        ("days(shipped_on, ordered_on)", {"shipped_on", "ordered_on"}),
        ("customer.credit * 2", {"customer.credit"}),
        ("abs(1.5)", set()),
    ],
)
def test_fields_of(expression, fields):
    assert fields_of(expression) == fields


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "qty ** 2",
        "qty % 2",
        "qty // 2",
        "'text'",
        "True + qty",
        "qty if qty else 0",
        "qty > 1",
        "a.b.c",
        "qty.__class__",
        "__import__('os')",
        "open('x')",
        "round(qty, digits=1)",
        "round(qty, 1.5)",
        "round(qty, cost)",
        "days(qty)",
        "coalesce(qty)",
        "(lambda: 1)()",
        "[qty]",
        "qty; 1",
        "x" * 501,
    ],
)
def test_parse_refuses(expression):
    with pytest.raises(ExpressionError):
        parse(expression)


# Running


async def test_arithmetic_true_division_and_null(ctx, orders):
    result = await _run(
        ctx,
        columns=[
            _col("name"),
            _col("left", expression="qty - delivered", fieldtype="Int"),
            _col("left_or_all", expression="qty - coalesce(delivered, 0)", fieldtype="Int"),
            _col("half", expression="qty / 2", fieldtype="Float"),
            _col("margin", expression="round((price - cost) / price * 100, 1)"),
        ],
    )
    assert _by_name(result, "left") == {"O1": 6, "O2": None, "O3": 0}
    assert _by_name(result, "left_or_all") == {"O1": 6, "O2": 7, "O3": 0}
    assert _by_name(result, "half") == {"O1": 5.0, "O2": 3.5, "O3": 1.5}
    # 20.0 and 25.0; a zero price is empty, not an error.
    assert {k: v and float(v) for k, v in _by_name(result, "margin").items()} == {
        "O1": 20.0,
        "O2": 25.0,
        "O3": None,
    }
    assert [c["fieldname"] for c in result["columns"]] == [
        "name",
        "left",
        "left_or_all",
        "half",
        "margin",
    ]


async def test_days_between_dates(ctx, orders):
    result = await _run(
        ctx, columns=[_col("name"), _col("lead", expression="days(shipped_on, ordered_on)")]
    )
    assert _by_name(result, "lead") == {"O1": 3, "O2": None, "O3": 10}


async def test_sorts_filters_and_aggregates(ctx, orders):
    left = _col("left", expression="qty - coalesce(delivered, 0)", fieldtype="Int")
    result = await _run(ctx, columns=[_col("name"), left], sort_by="left", sort_order="desc")
    assert [r["name"] for r in result["data"]] == ["O2", "O1", "O3"]

    result = await _run(ctx, columns=[_col("name"), left], filters={"left__gt": 0})
    assert {r["name"] for r in result["data"]} == {"O1", "O2"}

    result = await _run(
        ctx,
        columns=[_col("name"), left],
        conditions=[{"fieldname": "left", "op": "=", "value": "0"}],
    )
    assert [r["name"] for r in result["data"]] == ["O3"]

    result = await _run(
        ctx,
        columns=[_col("status"), {**left, "aggregation": "sum"}],
        sort_by="status",
    )
    assert result["data"] == [{"status": "Done", "left": 0}, {"status": "Open", "left": 13}]
    assert "drilldown" in result["meta"]

    # Grouped by a computed column, a list can't follow - no drill-down.
    result = await _run(ctx, columns=[left, _col("name", aggregation="count")])
    assert "drilldown" not in result["meta"]


async def test_hidden_field_leaves_the_column_out(ctx, orders):
    seller = make_user("cc-seller@grunt.example.com", roles=["Seller"])
    result = await _run(
        ctx,
        user=seller,
        columns=[
            _col("name"),
            _col("profit", expression="price - cost"),
            _col("total", expression="price * qty"),
        ],
    )
    assert [c["fieldname"] for c in result["columns"]] == ["name", "total"]
    assert "profit" not in result["data"][0]


async def test_unknown_field_or_bad_expression_is_a_422(ctx, orders):
    with pytest.raises(APIError) as e:
        await _run(ctx, columns=[_col("x", expression="nope * 2")])
    assert e.value.status_code == 422
    with pytest.raises(APIError):
        await _run(ctx, columns=[_col("x", expression="qty ** 2")])


# Saving


async def _save(ctx, columns):
    return await ctx.new_doc(
        "Report",
        {
            "report_name": f"Cc {len(columns)} {columns[0]['fieldname']}",
            "report_type": "List",
            "ref_doctype": "CcOrder",
            "columns": columns,
        },
    )


async def test_report_saves_a_valid_computed_column(ctx, orders):
    doc = await _save(ctx, [_col("status"), _col("left", expression="qty - delivered")])
    assert doc["columns"][1]["expression"] == "qty - delivered"


@pytest.mark.parametrize(
    "column",
    [
        _col("qty", expression="qty * 2"),  # a field's name
        _col("два", expression="qty * 2"),
        _col("bad name", expression="qty * 2"),
        _col("x", expression="qty ** 2"),
    ],
)
async def test_report_refuses_a_bad_computed_column(ctx, orders, column):
    with pytest.raises(APIError) as e:
        await _save(ctx, [column])
    assert e.value.status_code == 422


async def test_report_refuses_a_repeated_computed_name(ctx, orders):
    with pytest.raises(APIError) as e:
        await _save(ctx, [_col("x", expression="qty"), _col("x", expression="price")])
    assert e.value.status_code == 422
    assert "«x»" in str(e.value.detail)
