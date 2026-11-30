"""A Select value must be one of the field's options on save (#376)."""

import pytest
from fastapi import HTTPException

_PARENT = {
    "name": "SvOrder",
    "label": "Sv Order",
    "module": "core",
    "fields": [
        {"fieldname": "kind", "label": "Kind", "fieldtype": "Select", "options": "A\nB"},
        {"fieldname": "free", "label": "Free", "fieldtype": "Select"},
        {"fieldname": "items", "label": "Items", "fieldtype": "Table", "options": "SvOrderItem"},
    ],
}

_CHILD = {
    "name": "SvOrderItem",
    "label": "Sv Order Item",
    "module": "core",
    "is_child": True,
    "fields": [{"fieldname": "unit", "label": "Unit", "fieldtype": "Select", "options": "kg\npc"}],
}


@pytest.fixture
async def order_doctype(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**_CHILD, "__is_new": True})
    await save_doctype(doctype_data={**_PARENT, "__is_new": True})
    await ctx.db._session().commit()


@pytest.mark.asyncio
async def test_value_outside_the_options_is_rejected(ctx):
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("ToDo", {"description": "x", "status": "Bogus"})
    assert exc.value.status_code == 422
    assert "Bogus" in str(exc.value.detail)

    todo = await ctx.new_doc("ToDo", {"description": "x", "status": "Closed"})
    with pytest.raises(HTTPException, match="Bogus"):
        await ctx.save_doc("ToDo", todo.name, {"status": "Bogus"})
    assert await ctx.db.get_value("ToDo", todo.name, "status") == "Closed"


@pytest.mark.asyncio
async def test_option_in_another_case_is_stored_as_the_option(ctx):
    todo = await ctx.new_doc("ToDo", {"description": "x", "priority": "high"})
    assert await ctx.db.get_value("ToDo", todo.name, "priority") == "High"


@pytest.mark.asyncio
async def test_unchanged_stored_value_keeps_saving(ctx):
    """An option removed later must not lock the documents that hold it."""
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await ctx.db.set_value("ToDo", todo.name, "status", "Legacy")
    await ctx.save_doc("ToDo", todo.name, {"status": "Legacy", "description": "y"})
    assert await ctx.db.get_value("ToDo", todo.name, "description") == "y"


@pytest.mark.asyncio
async def test_field_without_options_and_child_rows(ctx, order_doctype):
    order = await ctx.new_doc(
        "SvOrder", {"kind": "A", "free": "anything", "items": [{"unit": "kg"}]}
    )
    with pytest.raises(HTTPException, match="ton"):
        await ctx.new_doc("SvOrder", {"kind": "A", "items": [{"unit": "ton"}]})

    # A stored child value outside the options stays while the row is unchanged.
    [row] = (await ctx.get_doc("SvOrder", order.name))["items"]
    await ctx.db.set_value("SvOrderItem", row["name"], "unit", "box")
    stored = await ctx.get_doc("SvOrder", order.name)
    items = [dict(r) for r in stored["items"]]
    await ctx.save_doc("SvOrder", order.name, {"kind": "B", "items": items})
    assert await ctx.db.get_value("SvOrder", order.name, "kind") == "B"


async def _script(ctx, event: str, script: str) -> None:
    await ctx.new_doc(
        "ServerScript",
        {"script_type": "DocType Event", "ref_doctype": "ToDo", "event": event, "script": script},
    )


@pytest.mark.asyncio
async def test_value_set_by_a_hook_is_checked(ctx):
    """The check runs on the row about to be stored, after the save hooks."""
    await _script(
        ctx, "before_save", 'if doc["description"] == "bad":\n    doc["status"] = "Bogus"'
    )
    await _script(
        ctx, "validate", 'if doc["description"] == "lower":\n    doc["status"] = "closed"'
    )
    with pytest.raises(HTTPException, match="Bogus"):
        await ctx.new_doc("ToDo", {"description": "bad"})
    todo = await ctx.new_doc("ToDo", {"description": "lower"})
    assert await ctx.db.get_value("ToDo", todo.name, "status") == "Closed"

    other = await ctx.new_doc("ToDo", {"description": "x"})
    with pytest.raises(HTTPException, match="Bogus"):
        await ctx.save_doc("ToDo", other.name, {"description": "bad"})
