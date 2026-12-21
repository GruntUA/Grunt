"""``DocType.unique_together`` - a unique constraint over several fields.

Created by the schema sync as a partial unique index (a row with an empty
value is left out), refused while rows repeat the values, reported with the
fields' labels when a save breaks it.
"""

import re

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from grunt.db.schema import read_actual
from grunt.metadata.compiler import (
    compile_doctype_to_table,
    invalidate_table_cache,
    plan_sync,
    sync_table,
)
from grunt.metadata.doctype import DocType
from grunt.metadata.field import DocField
from grunt.metadata.registry import DocTypeRegistry

_ALLOCATION = {
    "name": "UtAllocation",
    "label": "Ut Allocation",
    "module": "core",
    "fields": [
        {"fieldname": "employee", "label": "Employee", "fieldtype": "Data"},
        {"fieldname": "year", "label": "Ut Year", "fieldtype": "Int"},
        {"fieldname": "days", "label": "Days", "fieldtype": "Int"},
    ],
}
_UNIQUE = {"unique_together": [["employee", "year"]]}
_TABLE = "grunt_core_ut_allocation"
_INDEX = f"uq_{_TABLE}_employee_year"


async def _save(ctx, data: dict, *, new: bool) -> None:
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**data, **({"__is_new": True} if new else {})})
    await ctx.db._session().commit()


async def _unique_indexes(engine) -> dict[str, list[str]]:
    """The table's unique indexes, read as the schema sync reads them. Not a
    bare ``inspect().get_indexes()``: on a pooled SQLite connection whose
    cached schema predates the table, its first call returned nothing."""
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, _TABLE)
    assert actual is not None
    return {name: list(cols) for name, cols in actual.unique_indexes.items()}


@pytest.fixture
async def allocation(ctx):
    await _save(ctx, {**_ALLOCATION, **_UNIQUE}, new=True)


@pytest.mark.asyncio
async def test_sync_creates_the_index_once(engine, allocation):
    assert (await _unique_indexes(engine))[_INDEX] == ["employee", "year"]
    table = compile_doctype_to_table(DocType.model_validate({**_ALLOCATION, **_UNIQUE}))
    async with engine.connect() as conn:
        assert await conn.run_sync(lambda c: plan_sync(c, table)) == []


@pytest.mark.asyncio
async def test_a_repeated_pair_is_refused_naming_the_fields(ctx, allocation):
    await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2027})
    await ctx.new_doc("UtAllocation", {"employee": "B", "year": 2026})

    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026, "days": 3})
    assert exc.value.status_code == 409
    detail = str(exc.value.detail)
    assert "Employee" in detail and "Ut Year" in detail


@pytest.mark.asyncio
async def test_rows_with_an_empty_value_are_left_out(ctx, allocation):
    await ctx.new_doc("UtAllocation", {"employee": "", "year": 2026})
    await ctx.new_doc("UtAllocation", {"employee": "", "year": 2026})
    await ctx.new_doc("UtAllocation", {"employee": "A"})
    await ctx.new_doc("UtAllocation", {"employee": "A"})
    rows = await ctx.db._session().execute(text(f"SELECT COUNT(*) FROM {_TABLE}"))
    assert rows.scalar() == 4


@pytest.mark.asyncio
async def test_added_over_duplicates_is_refused_then_added_once_fixed(ctx, engine):
    await _save(ctx, _ALLOCATION, new=True)
    first = await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.db._session().commit()

    with pytest.raises(Exception, match=r"\(.A., 2026\)"):
        await _save(ctx, {**_ALLOCATION, **_UNIQUE}, new=False)
    await ctx.db._session().rollback()
    assert _INDEX not in await _unique_indexes(engine)

    await ctx.save_doc("UtAllocation", first["name"], {"year": 2025})
    await _save(ctx, {**_ALLOCATION, **_UNIQUE}, new=False)
    assert _INDEX in await _unique_indexes(engine)


@pytest.mark.asyncio
async def test_removed_entry_drops_the_index(ctx, engine, allocation):
    await _save(ctx, _ALLOCATION, new=False)
    assert _INDEX not in await _unique_indexes(engine)


@pytest.mark.asyncio
async def test_a_child_table_may_be_unique_per_parent(ctx):
    child = {
        "name": "UtLine",
        "label": "Ut Line",
        "module": "core",
        "is_child": True,
        "fields": [{"fieldname": "item", "label": "Item", "fieldtype": "Data"}],
        "unique_together": [["parent_doctype", "parent_name", "parent_field", "item"]],
    }
    parent = {
        "name": "UtOrder",
        "label": "Ut Order",
        "module": "core",
        "fields": [
            {"fieldname": "lines", "label": "Lines", "fieldtype": "Table", "options": "UtLine"}
        ],
    }
    await _save(ctx, child, new=True)
    await _save(ctx, parent, new=True)
    await ctx.new_doc("UtOrder", {"lines": [{"item": "x"}, {"item": "y"}]})
    await ctx.new_doc("UtOrder", {"lines": [{"item": "x"}]})
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("UtOrder", {"lines": [{"item": "x"}, {"item": "x"}]})
    assert exc.value.status_code == 409


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        (["employee"], re.escape("['employee']")),
        (["employee", "employee"], re.escape("['employee', 'employee']")),
        (["employee", "yaer"], "yaer"),
        (["employee", "owner"], "owner"),
        (["employee", "parent_name"], "parent_name"),
    ],
)
def test_a_bad_entry_is_refused(entry, error):
    dt = DocType.model_validate({**_ALLOCATION, "unique_together": [entry]})
    with pytest.raises(HTTPException, match=error) as exc:
        DocTypeRegistry._validate_fields(dt)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_a_number_column_is_not_compared_with_empty_text(engine):
    """PostgreSQL refuses ``year != ''`` on an integer column - the index and
    the duplicate check compare only text columns with ``''``."""
    dt = DocType(
        name="UtNumbers",
        label="Numbers",
        module="test",
        fields=[
            DocField(fieldname="year", label="Year", fieldtype="Int"),
            DocField(fieldname="day", label="Day", fieldtype="Date"),
        ],
    )
    await sync_table(dt, engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO grunt_test_ut_numbers (name, owner, year) "
                "VALUES ('a', 'x', 1), ('b', 'x', 2)"
            )
        )
    invalidate_table_cache(dt.name)
    await sync_table(dt.model_copy(update={"unique_together": [["year", "day"]]}), engine)
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, "grunt_test_ut_numbers")
    assert actual is not None
    assert "uq_grunt_test_ut_numbers_year_day" in actual.unique_indexes
