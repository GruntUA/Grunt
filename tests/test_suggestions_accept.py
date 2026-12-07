"""A person acts on suggestions: accept (an ordinary save, as them, with the
source on the version), reject; suggestions follow the document."""

import pytest

from grunt.document.api import documents
from grunt.document.versioning import version_service
from grunt.errors import APIError
from grunt.integrations import field_sources as fs
from grunt.integrations import suggestions as sg
from tests.support import acting_as, make_user

pytestmark = pytest.mark.asyncio

SRC = "tst"
READER = "Sa Reader"
EDITOR = "Sa Editor"
CARD = {
    "name": "SaCard",
    "label": "SA Card",
    "module": "core",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {"fieldname": "position", "label": "Position", "fieldtype": "Data"},
        {"fieldname": "status", "label": "Status", "fieldtype": "Data"},
    ],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {"role": READER, "actions": ["read"]},
        {"role": EDITOR, "actions": ["read", "write", "create"]},
    ],
}


@pytest.fixture(autouse=True)
def sources():
    saved = dict(fs._REGISTRY)
    fs.register_field_sources(SRC, {"SaCard": {"position": "suggest", "status": "suggest"}})
    yield
    fs._REGISTRY.clear()
    fs._REGISTRY.update(saved)


@pytest.fixture
async def card(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**CARD, "__is_new": True})
    doc = await ctx.new_doc("SaCard", {"title": "A", "position": "Clerk", "status": "Active"})
    await ctx.db._session().commit()
    return doc["name"]


@pytest.fixture
def editor():
    return make_user("editor@example.com", roles=[EDITOR])


@pytest.fixture
def reader():
    return make_user("reader@example.com", roles=[READER])


async def _open(ctx, card, values, **kw) -> list[str]:
    await sg.sync_values("SaCard", card, values, source=SRC, **kw)
    return [s["name"] for s in await sg.list_for("SaCard", card)]


async def _status(ctx, name) -> str:
    return (await ctx.db.get_doc("ChangeSuggestion", name))["status"]


async def test_list_for_returns_open_suggestions_with_labels(ctx, card, reader):
    await sg.sync_values("SaCard", card, {"position": "Head"}, source=SRC)
    with acting_as(reader):
        [s] = await sg.list_for("SaCard", card)
    assert s["labels"] == {"position": "Position"}
    assert s["proposed_value"] == {"position": "Head"}


async def test_list_for_names_the_source_by_its_app_title(ctx, card):
    await ctx.new_doc("GruntInstalledApp", {"name": SRC, "title": "Test Source"})
    await sg.sync_values("SaCard", card, {"position": "Head"}, source=SRC)
    [s] = await sg.list_for("SaCard", card)
    assert s["source"] == SRC
    assert s["source_title"] == "Test Source"


async def test_source_title_falls_back_to_the_app_name(ctx):
    assert await sg.source_titles(["nope", "", None]) == {"nope": "nope"}


async def test_timeline_names_the_source_by_its_app_title(ctx, card, editor):
    from grunt.api.v1.document.history import get_timeline

    await ctx.new_doc("GruntInstalledApp", {"name": SRC, "title": "Test Source"})
    await sg.sync_values("SaCard", card, {"position": "Head"}, source=SRC)
    with acting_as(editor):
        [s] = await sg.list_for("SaCard", card)
        await sg.accept([s["name"]])
    items = await get_timeline("SaCard", card)
    [v] = [i for i in items if i["type"] == "version" and i.get("source")]
    assert (v["source"], v["source_title"]) == (SRC, "Test Source")


async def test_list_for_needs_read(ctx, card):
    stranger = make_user("x@example.com", roles=[])
    with acting_as(stranger), pytest.raises(APIError) as e:
        await sg.list_for("SaCard", card)
    assert e.value.status_code in (403, 404)


async def test_accept_saves_as_the_user_with_the_source(ctx, card, editor):
    [name] = await _open(ctx, card, {"position": "Head"})
    with acting_as(editor):
        result = await sg.accept([name])
    assert result == {"accepted": [name], "stale": [], "errors": {}}
    assert (await ctx.get_doc("SaCard", card))["position"] == "Head"
    version = (await version_service.get_versions(ctx.db._session(), "SaCard", card))[0]
    assert (version["user"], version["source"]) == (editor.name, SRC)
    assert await _status(ctx, name) == "Accepted"


async def test_accept_several_is_one_save(ctx, card, editor):
    names = await _open(ctx, card, {"position": "Head", "status": "Dismissed"})
    with acting_as(editor):
        result = await sg.accept(names)
    assert sorted(result["accepted"]) == sorted(names)
    versions = await version_service.get_versions(ctx.db._session(), "SaCard", card)
    assert len(versions) == 1


async def test_accept_without_write_is_refused(ctx, card, reader):
    [name] = await _open(ctx, card, {"position": "Head"})
    with acting_as(reader):
        result = await sg.accept([name])
    assert list(result["errors"]) == [name]
    assert await _status(ctx, name) == "Open"
    assert (await ctx.get_doc("SaCard", card))["position"] == "Clerk"


async def test_accept_after_the_document_changed_reports_stale(ctx, card, editor):
    [name] = await _open(ctx, card, {"position": "Head"})
    await ctx.db.bulk_update("SaCard", {"name": card}, {"position": "Driver"})
    with acting_as(editor):
        result = await sg.accept([name])
    assert (result["accepted"], result["stale"]) == ([name], [name])
    assert (await ctx.get_doc("SaCard", card))["position"] == "Head"


async def test_reject(ctx, card, editor):
    [name] = await _open(ctx, card, {"position": "Head"})
    with acting_as(editor):
        assert await sg.reject([name]) == 1
    row = await ctx.db.get_doc("ChangeSuggestion", name)
    assert (row["status"], row["resolved_by"]) == ("Rejected", editor.name)


async def test_reject_without_write_is_refused(ctx, card, reader):
    [name] = await _open(ctx, card, {"position": "Head"})
    with acting_as(reader):
        assert await sg.reject([name]) == 0
    assert await _status(ctx, name) == "Open"


async def test_manual_edit_to_the_proposed_value_outdates(ctx, card):
    [name] = await _open(ctx, card, {"position": "Head"})
    await ctx.save_doc("SaCard", card, {"position": "Head"})
    assert await _status(ctx, name) == "Outdated"


async def test_deleting_the_document_outdates_open_and_keeps_history(ctx, card, editor):
    [done, pending] = await _open(ctx, card, {"position": "Head", "status": "Gone"})
    with acting_as(editor):
        await sg.reject([done])
    await ctx.delete_doc("SaCard", card)
    assert await _status(ctx, done) == "Rejected"
    assert await _status(ctx, pending) == "Outdated"


async def test_mark_created_needs_the_create_right(ctx, card, reader):
    opened = await sg.suggest_create("SaCard", {"title": "B"}, source=SRC, source_key="b")
    assert opened
    name = opened.name
    created = (await ctx.new_doc("SaCard", {"title": "B"}))["name"]
    with acting_as(reader), pytest.raises(APIError):
        await sg.mark_created(name, created)
    assert await _status(ctx, name) == "Open"


async def test_mark_created_accepts_a_create_suggestion(ctx, card, editor):
    opened = await sg.suggest_create("SaCard", {"title": "B"}, source=SRC, source_key="b")
    assert opened
    name = opened.name
    with acting_as(editor):
        created = (await ctx.new_doc("SaCard", {"title": "B"}))["name"]
        await sg.mark_created(name, created)
    row = await ctx.db.get_doc("ChangeSuggestion", name)
    assert (row["status"], row["ref_name"]) == ("Accepted", created)


async def test_accept_create_makes_the_document_as_the_user(ctx, card, editor):
    opened = await sg.suggest_create("SaCard", {"title": "New"}, source=SRC, source_key="n")
    assert opened
    name = opened.name
    with acting_as(editor):
        result = await sg.accept([name])
    assert result["accepted"] == [name]
    row = await ctx.db.get_doc("ChangeSuggestion", name)
    assert row["status"] == "Accepted"
    assert (await ctx.get_doc("SaCard", row["ref_name"]))["title"] == "New"


async def test_create_without_create_right_is_refused(ctx, card, reader):
    opened = await sg.suggest_create("SaCard", {"title": "New"}, source=SRC, source_key="n")
    assert opened
    name = opened.name
    with acting_as(reader):
        result = await sg.accept([name])
    assert list(result["errors"]) == [name]


async def test_unknown_proposed_value_does_not_block_outdating(ctx, card):
    # A dismissal the source knows no date of: a person fills the date in the form.
    await sg.sync_values(
        "SaCard",
        card,
        {"position": "Gone", "status": None},
        source=SRC,
        groups=[("position", "status")],
    )
    [s] = await sg.list_for("SaCard", card)
    await ctx.save_doc("SaCard", card, {"position": "Gone", "status": "Dismissed"})
    assert (await ctx.db.get_doc("ChangeSuggestion", s["name"]))["status"] == "Outdated"


async def test_accepting_a_group_keeps_fields_the_source_does_not_know(ctx, card, editor):
    # From the list (bulk) a dismissal without a date must not wipe the document's date.
    await sg.sync_values(
        "SaCard",
        card,
        {"status": "Gone", "position": None},
        source=SRC,
        groups=[("position", "status")],
    )
    [s] = await sg.list_for("SaCard", card)
    with acting_as(editor):
        result = await sg.accept([s["name"]])
    assert result["accepted"] == [s["name"]]
    doc = await ctx.get_doc("SaCard", card)
    assert (doc["status"], doc["position"]) == ("Gone", "Clerk")


async def test_list_for_hides_fields_the_reader_may_not_see(ctx, card):
    from grunt.api.v1.meta import save_doctype

    perms = [
        p if p["role"] != READER else {**p, "hidden_fields": ["position"]}
        for p in CARD["permissions"]
    ]
    await save_doctype(doctype_data={**CARD, "permissions": perms})
    await sg.sync_values("SaCard", card, {"position": "Head", "status": "Gone"}, source=SRC)
    reader = make_user("hidden@example.com", roles=[READER])
    with acting_as(reader):
        rows = await sg.list_for("SaCard", card)
    assert [r["fields"] for r in rows] == [["status"]]
    assert all("position" not in (r["proposed_value"] or {}) for r in rows)


async def test_mark_created_refuses_a_document_made_before_the_suggestion(ctx, card, editor):
    opened = await sg.suggest_create("SaCard", {"title": "B"}, source=SRC, source_key="b")
    assert opened
    name = opened.name
    with acting_as(editor), pytest.raises(APIError):
        await sg.mark_created(name, card)  # an older document, not made for it
    assert await _status(ctx, name) == "Open"


async def test_create_accepted_meanwhile_makes_no_second_document(ctx, card, editor, monkeypatch):
    """Two people accept one create suggestion at once: one document."""
    opened = await sg.suggest_create("SaCard", {"title": "Twice"}, source=SRC, source_key="t")
    assert opened
    name = opened.name
    may = sg._may

    async def other_request_accepts_first(*a, **kw):
        await sg._write(name, {"status": "Accepted"})  # its own transaction, committed
        return await may(*a, **kw)

    monkeypatch.setattr(sg, "_may", other_request_accepts_first)
    with acting_as(editor):
        result = await sg.accept([name])
    assert list(result["errors"]) == [name]
    titles = [d["title"] for d in await ctx.db.get_all("SaCard", fields=["title"], limit=None)]
    assert "Twice" not in titles


async def test_document_deleted_during_accept_does_not_stop_the_rest(
    ctx, card, editor, monkeypatch
):
    other = (await ctx.new_doc("SaCard", {"title": "B", "position": "Clerk"}))["name"]
    [gone] = await _open(ctx, card, {"position": "Head"})
    await sg.sync_values("SaCard", other, {"position": "Head"}, source=SRC)
    [kept] = [s["name"] for s in await sg.list_for("SaCard", other)]
    may = sg._may
    calls = []

    async def deleted_after_the_check(*a, **kw):
        ok = await may(*a, **kw)
        if not calls:
            calls.append(1)
            await documents.delete_doc("SaCard", card, ignore_permissions=True)
        return ok

    monkeypatch.setattr(sg, "_may", deleted_after_the_check)
    with acting_as(editor):
        result = await sg.accept([gone, kept])
    assert result["accepted"] == [kept]
    assert list(result["errors"]) == [gone]
