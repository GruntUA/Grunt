"""Dashboard widgets compute as the viewer: no numbers about rows they cannot read."""

import pytest

from tests.test_aggregate import ALICE, create_deals, user_switch


@pytest.fixture
async def deals(ctx, db_session, engine):
    await create_deals(db_session, engine)


@pytest.fixture
def as_user(db_session, engine):
    return user_switch(db_session, engine)


def _widget(widget_type: str, **kwargs) -> dict:
    return {
        "name": f"w-{widget_type}",
        "widget_type": widget_type,
        "ref_doctype": "AggDeal",
        "period": "last_month",
        **kwargs,
    }


async def _compute(widget):
    from grunt.api.v1.dashboard import _compute_widget_data

    return await _compute_widget_data(widget)


@pytest.mark.asyncio
async def test_row_level_rules_shape_every_widget(deals, as_user):
    async with as_user("admin@grunt.example.com", ["System Manager"]):
        assert (await _compute(_widget("metric", aggregation="count")))["value"] == 4
        assert (await _compute(_widget("shortcut")))["count"] == 4

    async with as_user(ALICE, ["Seller"]):  # sees only her own 3 deals
        assert (await _compute(_widget("metric", aggregation="count")))["value"] == 3
        metric = await _compute(_widget("metric", aggregation="sum", field="amount"))
        assert metric["value"] == 400.0
        assert (await _compute(_widget("shortcut")))["count"] == 3

        donut = await _compute(_widget("donut", group_by="status"))
        assert dict(zip(donut["labels"], donut["values"], strict=True)) == {"Won": 2, "Open": 1}

        table = await _compute(
            _widget("table", group_by="status", aggregation="sum", field="amount")
        )
        assert {r["label"]: r["value"] for r in table["rows"]} == {"Won": 300.0, "Open": 100.0}


@pytest.mark.asyncio
async def test_hidden_fields_and_no_access(deals, as_user):
    async with as_user(ALICE, ["Seller"]):
        # "cost" is permission-hidden for Sellers -> the widget stays empty.
        hidden = await _compute(_widget("metric", aggregation="sum", field="cost"))
        assert hidden["value"] == 0
        table = await _compute(_widget("table", group_by="cost"))
        assert table["rows"] == []

    async with as_user("nobody@grunt.example.com", []):
        assert await _compute(_widget("metric", aggregation="count")) is None
        assert await _compute(_widget("shortcut")) is None


@pytest.mark.asyncio
async def test_donut_and_chart_sum_a_field(deals, as_user):
    async with as_user(ALICE, ["Seller"]):  # лише її 3 угоди
        donut = await _compute(
            _widget("donut", group_by="status", aggregation="sum", field="amount")
        )
        assert dict(zip(donut["labels"], donut["values"], strict=True)) == {
            "Won": 300.0,
            "Open": 100.0,
        }

        chart = await _compute(
            _widget(
                "chart_area",
                date_field="deal_date",
                period="all",
                aggregation="sum",
                field="amount",
            )
        )
        assert sum(chart["values"]) == 400.0  # сума, а не кількість (3)
        counted = await _compute(_widget("chart_area", date_field="deal_date", period="all"))
        assert sum(counted["values"]) == 3
