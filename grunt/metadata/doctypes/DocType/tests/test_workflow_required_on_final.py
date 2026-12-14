"""``required_on_final``: a field may stay empty until the document reaches a
final workflow state - the transition there, and edits in it, need it filled."""

import pytest
from fastapi import HTTPException

import grunt
from grunt.api.v1.meta import get_doctype, save_doctype
from grunt.metadata.doctypes.DocType.tests.test_workflow import _create_workflow
from tests.support import make_user

ROW = {
    "name": "TicketStep",
    "label": "Ticket step",
    "module": "crm",
    "is_child": True,
    "fields": [
        {"fieldname": "step", "label": "Step", "fieldtype": "Data"},
        {"fieldname": "result", "label": "Result", "fieldtype": "Data", "required_on_final": True},
        {
            "fieldname": "checked",
            "label": "Checked",
            "fieldtype": "Data",
            "required_on_final": True,
            "default": "yes",
        },
    ],
}

DOCTYPE = {
    "name": "Ticket",
    "label": "Ticket",
    "module": "crm",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {"fieldname": "status", "label": "Status", "fieldtype": "Data"},
        {
            "fieldname": "resolution",
            "label": "Resolution",
            "fieldtype": "Data",
            "required_on_final": True,
        },
        {"fieldname": "steps", "label": "Steps", "fieldtype": "Table", "options": "TicketStep"},
    ],
    "permissions": [{"role": "Agent", "actions": ["read", "write", "create"]}],
}

WORKFLOW = {
    "document_type": "Ticket",
    "workflow_state_field": "status",
    "states": [
        {"state": "Open", "is_initial": True},
        {"state": "Review"},
        {"state": "Closed", "label": "Closed", "is_final": True},
    ],
    "transitions": [
        {"action": "Send", "from_state": "Open", "to_state": "Review"},
        {"action": "Close", "from_state": "Review", "to_state": "Closed"},
        {
            "action": "Resolve",
            "from_state": "Open",
            "to_state": "Closed",
            "prompt_fields": "resolution",
        },
    ],
}

AGENT = make_user("agent@grunt.example.com", roles=["Agent"])


async def _setup(ctx) -> None:
    await save_doctype(doctype_data={**ROW, "__is_new": True})
    await save_doctype(doctype_data={**DOCTYPE, "__is_new": True})
    await ctx.db._session().commit()
    await _create_workflow(ctx, WORKFLOW)


async def _errors(call) -> list[str]:
    with pytest.raises(HTTPException) as excinfo:
        await call
    assert excinfo.value.status_code == 422
    detail = excinfo.value.detail
    assert isinstance(detail, list)
    return detail


@pytest.mark.asyncio
async def test_saved_in_parts_but_closed_only_when_filled(ctx, db_session, engine):
    await _setup(ctx)
    async with grunt.context(db_session, engine, AGENT):
        # Not final yet - the empty resolution is fine.
        doc = await grunt.new_doc("Ticket", {"title": "Printer"})
        await grunt.save_doc("Ticket", doc.name, {"title": "Printer on floor 2"})
        await grunt.submit("Ticket", doc.name, "Send")

        errors = await _errors(grunt.submit("Ticket", doc.name, "Close"))
        assert len(errors) == 1 and errors[0].startswith("resolution: ")
        assert "Resolution" in errors[0]
        assert (await grunt.get_doc("Ticket", doc.name))["status"] == "Review"

        await grunt.save_doc("Ticket", doc.name, {"resolution": "Toner replaced"})
        closed = await grunt.submit("Ticket", doc.name, "Close")
    assert closed["status"] == "Closed"


@pytest.mark.asyncio
async def test_the_transition_dialog_may_fill_it(ctx, db_session, engine):
    await _setup(ctx)
    async with grunt.context(db_session, engine, AGENT):
        doc = await grunt.new_doc("Ticket", {"title": "VPN"})
        await _errors(grunt.submit("Ticket", doc.name, "Resolve", {"resolution": ""}))
        closed = await grunt.submit("Ticket", doc.name, "Resolve", {"resolution": "Reset"})
    assert closed["resolution"] == "Reset"


@pytest.mark.asyncio
async def test_in_a_final_state_it_cannot_be_cleared(ctx, db_session, engine):
    await _setup(ctx)
    async with grunt.context(db_session, engine, AGENT):
        doc = await grunt.new_doc("Ticket", {"title": "Mail"})
        await grunt.submit("Ticket", doc.name, "Resolve", {"resolution": "Quota raised"})

        errors = await _errors(grunt.save_doc("Ticket", doc.name, {"resolution": ""}))
        assert errors[0].startswith("resolution: ")
        # An edit that leaves the field alone is not checked.
        await grunt.save_doc("Ticket", doc.name, {"title": "Mail quota"})


@pytest.mark.asyncio
async def test_an_old_closed_document_stays_editable(ctx, db_session, engine):
    """Closed before the flag was set: a partial edit that doesn't touch the
    empty field passes, as ``required`` does on a partial update."""
    await _setup(ctx)
    doc = await ctx.new_doc("Ticket", {"title": "Old", "status": "Closed"}, ignore_required=True)
    await ctx.db._session().commit()
    async with grunt.context(db_session, engine, AGENT):
        saved = await grunt.save_doc("Ticket", doc["name"], {"title": "Old, renamed"})
        # The form sends the whole document - the field still empty as stored.
        stored = await grunt.get_doc("Ticket", doc["name"])
        await grunt.save_doc("Ticket", doc["name"], {**stored, "title": "Old, again"})
    assert saved["title"] == "Old, renamed"


@pytest.mark.asyncio
async def test_a_row_added_in_a_final_state_must_be_complete(ctx, db_session, engine):
    await _setup(ctx)
    doc = await ctx.new_doc(
        "Ticket",
        {"title": "Old", "status": "Closed", "steps": [{"step": "Was empty"}]},
        ignore_required=True,
    )
    await ctx.db._session().commit()
    async with grunt.context(db_session, engine, AGENT):
        stored = await grunt.get_doc("Ticket", doc["name"])
        rows = [dict(r) for r in stored["steps"]]
        # The stored row may stay as empty as it was.
        await grunt.save_doc("Ticket", doc["name"], {"steps": rows})
        errors = await _errors(
            grunt.save_doc("Ticket", doc["name"], {"steps": [*rows, {"step": "New"}]})
        )
    assert len(errors) == 1 and errors[0].startswith("steps: ") and "2" in errors[0]


@pytest.mark.asyncio
async def test_rows_of_a_child_table_count_too(ctx, db_session, engine):
    await _setup(ctx)
    async with grunt.context(db_session, engine, AGENT):
        doc = await grunt.new_doc(
            "Ticket",
            {"title": "Laptop", "steps": [{"step": "Diagnose", "result": "Disk"}, {"step": "Fix"}]},
        )
        errors = await _errors(
            grunt.submit("Ticket", doc.name, "Resolve", {"resolution": "Disk replaced"})
        )
        assert len(errors) == 1 and errors[0].startswith("steps: ")
        assert "2" in errors[0]


@pytest.mark.asyncio
async def test_created_straight_into_a_final_state(ctx):
    """The system user may create a document in any state - the field is still
    required there, unless the import skips required fields."""
    await _setup(ctx)
    await _errors(ctx.new_doc("Ticket", {"title": "Imported", "status": "Closed"}))
    await ctx.new_doc("Ticket", {"title": "Imported", "status": "Closed"}, ignore_required=True)


@pytest.mark.asyncio
async def test_meta_lists_the_final_states(ctx):
    await _setup(ctx)
    meta = await get_doctype("Ticket")
    assert meta["workflow_final_states"] == ["Closed"]
