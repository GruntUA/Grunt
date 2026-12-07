"""Who sees change suggestions: whoever may read the document they are about -
row-level rules included - and, for a suggestion without a document (create,
a note on the DocType), whoever may read its DocType. No roles of their own."""

import pytest
from fastapi import HTTPException

import grunt
from grunt.integrations import field_sources as fs
from grunt.integrations import suggestions as sg
from tests.support import make_user

pytestmark = pytest.mark.asyncio

SRC = "tst"
CLERK = "Sx Clerk"
CARD = {
    "name": "SxCard",
    "label": "SX Card",
    "module": "core",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {"fieldname": "position", "label": "Position", "fieldtype": "Data"},
    ],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {"role": CLERK, "actions": ["read"], "match": "owner == user"},
    ],
}


@pytest.fixture(autouse=True)
def sources():
    saved = dict(fs._REGISTRY)
    fs.register_field_sources(SRC, {"SxCard": {"position": "suggest"}})
    yield
    fs._REGISTRY.clear()
    fs._REGISTRY.update(saved)


@pytest.fixture
async def suggestions(ctx):
    """``{label: suggestion name}``: an update on the clerk's own card and on
    another one, a create suggestion and a note on the DocType as a whole."""
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**CARD, "__is_new": True})
    mine = (await ctx.new_doc("SxCard", {"title": "Mine", "position": "Clerk"}))["name"]
    other = (await ctx.new_doc("SxCard", {"title": "Other", "position": "Clerk"}))["name"]
    await ctx.set_value("SxCard", mine, "owner", "clerk@example.com")
    out = {}
    for label, card in (("mine", mine), ("other", other)):
        await sg.sync_values("SxCard", card, {"position": "Head"}, source=SRC)
        [row] = await ctx.db.get_all(
            "ChangeSuggestion", filters={"ref_name": card}, fields=["name"], limit=1
        )
        out[label] = row["name"]
    created = await sg.suggest_create("SxCard", {"title": "New"}, source=SRC, source_key="new")
    note = await sg.suggest_note("SxCard", None, source=SRC, source_key="n", note="Check")
    assert created and note
    out["create"], out["note"] = created.name, note.name
    await ctx.db._session().commit()
    return out


async def _visible(db_session, engine, user) -> set[str]:
    async with grunt.context(db_session, engine, user):
        return {r["name"] for r in await grunt.get_list("ChangeSuggestion", limit=100)}


async def test_reader_sees_suggestions_on_documents_they_may_read(suggestions, db_session, engine):
    clerk = make_user("clerk@example.com", roles=[CLERK])
    expected = {suggestions[k] for k in ("mine", "create", "note")}
    assert await _visible(db_session, engine, clerk) == expected


async def test_suggestion_on_an_unreadable_document_is_forbidden(suggestions, db_session, engine):
    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        assert (await grunt.get_doc("ChangeSuggestion", suggestions["mine"])).kind == "Update"
        with pytest.raises(HTTPException) as exc:
            await grunt.get_doc("ChangeSuggestion", suggestions["other"])
        assert exc.value.status_code == 403


async def test_without_read_on_the_doctype_nothing_is_visible(suggestions, db_session, engine):
    """Not even the suggestions without a document: they follow the DocType."""
    stranger = make_user("stranger@example.com", roles=[])
    assert await _visible(db_session, engine, stranger) == set()


async def test_suggestions_are_read_only_for_readers(suggestions, db_session, engine):
    """Acting on them goes through accept / reject, with the document's rights."""
    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        with pytest.raises(HTTPException) as exc:
            await grunt.save_doc("ChangeSuggestion", suggestions["mine"], {"status": "Accepted"})
        assert exc.value.status_code == 403
