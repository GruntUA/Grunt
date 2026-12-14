"""grunt.sync_values - an integration hands over values, the core writes what the
integration owns or may fill and turns the rest into ChangeSuggestions."""

import pytest

from grunt.document.versioning import version_service
from grunt.integrations import field_sources as fs
from grunt.integrations.suggestions import (
    suggest_create,
    suggest_note,
    sweep_suggestions,
    sync_values,
)

pytestmark = pytest.mark.asyncio

SRC = "tst"
CARD = {
    "name": "SvCard",
    "label": "SV Card",
    "module": "core",
    "fields": [
        {"fieldname": "code", "label": "Code", "fieldtype": "Data", "required": True},
        {"fieldname": "login", "label": "Login", "fieldtype": "Data"},
        {"fieldname": "birth", "label": "Birth", "fieldtype": "Date"},
        {"fieldname": "position", "label": "Position", "fieldtype": "Data"},
        {
            "fieldname": "status",
            "label": "Status",
            "fieldtype": "Select",
            "options": "Active\nDismissed",
        },
        {"fieldname": "dismissal_date", "label": "Dismissed on", "fieldtype": "Date"},
        {"fieldname": "free", "label": "Free", "fieldtype": "Data"},
    ],
    "permissions": [{"role": "System Manager", "actions": ["read", "write", "create", "delete"]}],
}
SOURCES = {
    "SvCard": {
        "login": "own",
        "birth": "fill",
        "position": "suggest",
        "status": "suggest",
        "dismissal_date": "suggest",
    }
}


@pytest.fixture(autouse=True)
def sources():
    saved = dict(fs._REGISTRY)
    fs.register_field_sources(SRC, SOURCES)
    yield
    fs._REGISTRY.clear()
    fs._REGISTRY.update(saved)


@pytest.fixture
async def card(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**CARD, "__is_new": True})
    doc = await ctx.new_doc("SvCard", {"code": "1", "position": "Clerk", "status": "Active"})
    await _commit(ctx)
    return doc["name"]


async def _commit(ctx) -> None:
    await ctx.db._session().commit()


async def _versions(ctx, name) -> list[dict]:
    return await version_service.get_versions(ctx.db._session(), "SvCard", name)


async def _suggestions(ctx, **filters) -> list[dict]:
    return await ctx.db.get_all(
        "ChangeSuggestion",
        filters={"source": SRC, **filters},
        fields=["*"],
        order_by="created_at",
        order="asc",
        limit=None,
    )


async def test_own_field_is_written_with_the_source(ctx, card):
    result = await sync_values("SvCard", card, {"login": "ivan"}, source=SRC)
    assert result.written == ["login"]
    assert (await ctx.get_doc("SvCard", card))["login"] == "ivan"
    [version] = await _versions(ctx, card)
    assert version["source"] == SRC


async def test_fill_writes_only_an_empty_field(ctx, card):
    await sync_values("SvCard", card, {"birth": "1990-01-02"}, source=SRC)
    assert str((await ctx.get_doc("SvCard", card))["birth"]) == "1990-01-02"
    assert await _suggestions(ctx) == []


async def test_fill_suggests_when_the_filled_value_differs(ctx, card):
    await sync_values("SvCard", card, {"birth": "1990-01-02"}, source=SRC)
    result = await sync_values("SvCard", card, {"birth": "1991-05-05"}, source=SRC)
    assert (result.written, result.suggested) == ([], ["birth"])
    assert str((await ctx.get_doc("SvCard", card))["birth"]) == "1990-01-02"
    [s] = await _suggestions(ctx)
    assert s["proposed_value"] == {"birth": "1991-05-05"}


async def test_unknown_value_suggests_nothing(ctx, card):
    result = await sync_values("SvCard", card, {"position": None}, source=SRC)
    assert result.suggested == []
    assert await _suggestions(ctx) == []


async def test_unknown_value_in_a_group_is_not_a_difference(ctx, card):
    await ctx.save_doc("SvCard", card, {"status": "Dismissed", "dismissal_date": "2026-11-01"})
    result = await sync_values(
        "SvCard",
        card,
        {"status": "Dismissed", "dismissal_date": None},
        source=SRC,
        groups=[("status", "dismissal_date")],
    )
    assert result.suggested == []
    assert await _suggestions(ctx) == []


async def test_suggest_opens_a_suggestion_and_leaves_the_document(ctx, card):
    result = await sync_values(
        "SvCard",
        card,
        {"position": "Head"},
        source=SRC,
        source_key="ivan",
        notes={"position": "Changed in the source"},
    )
    assert result.suggested == ["position"]
    assert (await ctx.get_doc("SvCard", card))["position"] == "Clerk"
    [s] = await _suggestions(ctx)
    assert (s["kind"], s["ref_name"], s["fields"], s["status"]) == (
        "Update",
        card,
        "position",
        "Open",
    )
    assert s["current_value"] == {"position": "Clerk"}
    assert s["proposed_value"] == {"position": "Head"}
    assert s["source_key"] == "ivan"
    assert s["note"] == "Changed in the source"


async def test_same_sync_twice_changes_nothing(ctx, card):
    values = {"login": "ivan", "birth": "1990-01-02", "position": "Head"}
    await sync_values("SvCard", card, values, source=SRC)
    await _commit(ctx)
    versions = len(await _versions(ctx, card))
    [before] = await _suggestions(ctx)

    result = await sync_values("SvCard", card, values, source=SRC)

    assert (result.written, result.closed) == ([], 0)
    assert len(await _versions(ctx, card)) == versions
    [after] = await _suggestions(ctx)
    assert after["modified_at"] == before["modified_at"]


async def test_matching_value_outdates_the_open_suggestion(ctx, card):
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    result = await sync_values("SvCard", card, {"position": "Clerk"}, source=SRC)
    assert result.closed == 1
    [s] = await _suggestions(ctx)
    assert s["status"] == "Outdated"


async def test_changed_proposal_replaces_the_open_suggestion(ctx, card):
    """A person accepts what they saw: a new proposal is a new suggestion, the
    one on their screen is no longer open."""
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    await sync_values("SvCard", card, {"position": "Chief"}, source=SRC)
    rows = [(s["status"], s["proposed_value"]) for s in await _suggestions(ctx)]
    assert rows == [("Outdated", {"position": "Head"}), ("Open", {"position": "Chief"})]


async def test_same_proposal_on_a_changed_document_keeps_the_suggestion(ctx, card):
    first = await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    await ctx.save_doc("SvCard", card, {"position": "Driver"})
    again = await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    [s] = await _suggestions(ctx)
    assert (first.suggested, first.new) == (["position"], ["position"])
    # Still open, the same proposal: not counted as new by a sync's report.
    assert (again.suggested, again.new) == (["position"], [])
    assert (s["status"], s["current_value"]) == ("Open", {"position": "Driver"})


async def test_rejection_holds_only_until_the_proposal_changes(ctx, card):
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    [head] = await _suggestions(ctx)
    await ctx.save_doc("ChangeSuggestion", head["name"], {"status": "Rejected"})
    await sync_values("SvCard", card, {"position": "Chief"}, source=SRC)
    # The source is back at the rejected value - a new discrepancy, shown again.
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    rows = [(s["status"], s["proposed_value"]["position"]) for s in await _suggestions(ctx)]
    assert rows == [("Rejected", "Head"), ("Outdated", "Chief"), ("Open", "Head")]


async def test_text_that_reads_as_a_number_is_still_text(ctx, card):
    await sync_values("SvCard", card, {"login": "0012"}, source=SRC)
    result = await sync_values("SvCard", card, {"login": "12"}, source=SRC)
    assert result.written == ["login"]
    assert (await ctx.get_doc("SvCard", card))["login"] == "12"


async def test_dropped_group_is_outdated_when_the_values_match_again(ctx, card):
    await sync_values(
        "SvCard",
        card,
        {"position": "Head", "status": "Dismissed"},
        source=SRC,
        groups=[("position", "status")],
    )
    await sync_values("SvCard", card, {"position": "Clerk", "status": "Active"}, source=SRC)
    [s] = await _suggestions(ctx)
    assert (s["fields"], s["status"]) == ("position,status", "Outdated")


async def test_outdating_a_rejection_keeps_who_rejected_it(ctx, card):
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    [s] = await _suggestions(ctx)
    at = "2026-12-01T10:00:00+00:00"
    rejected = {"status": "Rejected", "resolved_by": "u1", "resolved_at": at}
    await ctx.save_doc("ChangeSuggestion", s["name"], rejected)
    await sync_values("SvCard", card, {"position": "Clerk"}, source=SRC)
    [s] = await _suggestions(ctx)
    assert (s["status"], s["resolved_by"]) == ("Outdated", "u1")
    assert str(s["resolved_at"]).startswith("2026-12-01")


async def test_a_person_saving_during_the_sync_keeps_their_value(ctx, card, monkeypatch):
    """The sync read the document, then a person saved it before the sync wrote:
    the sync must not write over them (it reports and retries next time)."""
    from grunt.integrations import suggestions as sg

    upsert = sg._upsert

    async def person_saves_meanwhile(*a, **kw):
        await ctx.save_doc("SvCard", card, {"birth": "1990-05-05"})
        return await upsert(*a, **kw)

    monkeypatch.setattr(sg, "_upsert", person_saves_meanwhile)
    result = await sync_values(
        "SvCard", card, {"birth": "2000-01-01", "position": "Head"}, source=SRC
    )
    assert result.error
    assert str((await ctx.get_doc("SvCard", card))["birth"]) == "1990-05-05"


async def test_note_on_a_document_needs_a_declared_doctype(ctx, card):
    with pytest.raises(ValueError, match="field_sources"):
        await suggest_note("ToDo", "x", source=SRC, source_key="k", note="Check")


async def test_group_is_one_suggestion(ctx, card):
    await sync_values(
        "SvCard",
        card,
        {"status": "Dismissed", "dismissal_date": "2026-11-30"},
        source=SRC,
        groups=[("status", "dismissal_date")],
    )
    [s] = await _suggestions(ctx)
    assert s["fields"] == "dismissal_date,status"
    assert s["current_value"] == {"status": "Active", "dismissal_date": None}
    assert s["proposed_value"] == {"status": "Dismissed", "dismissal_date": "2026-11-30"}


async def test_rejected_stays_silent_until_a_value_changes(ctx, card):
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    [s] = await _suggestions(ctx)
    await ctx.save_doc("ChangeSuggestion", s["name"], {"status": "Rejected"})

    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    assert [x["status"] for x in await _suggestions(ctx)] == ["Rejected"]

    # A person changed the document to a third value: a new difference.
    await ctx.save_doc("SvCard", card, {"position": "Driver"})
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC)
    assert [x["status"] for x in await _suggestions(ctx)] == ["Rejected", "Open"]


async def test_undeclared_field_is_refused_in_debug(ctx, card):
    with pytest.raises(ValueError, match="free"):
        await sync_values("SvCard", card, {"free": "x"}, source=SRC)


@pytest.fixture
def broken_cards():
    """Cards with code "broken" fail validation - an old card that breaks a newer rule."""
    from grunt.document.base import Document
    from grunt.document.registry import document_registry
    from grunt.errors import throw

    class SvCard(Document):
        async def validate(self) -> None:
            if self.code == "broken":
                throw("Code is not valid")

    document_registry.register("SvCard", SvCard)
    yield
    document_registry._controllers.pop("SvCard", None)


async def test_invalid_document_leaves_a_note_and_the_sync_goes_on(ctx, card, broken_cards):
    other = (await ctx.new_doc("SvCard", {"code": "2"}))["name"]
    await ctx.db.bulk_update("SvCard", {"name": card}, {"code": "broken"})
    await _commit(ctx)

    result = await sync_values("SvCard", card, {"login": "ivan"}, source=SRC, source_key="ivan")
    assert result.error and "Code is not valid" in result.error
    assert (await ctx.get_doc("SvCard", card))["login"] is None
    [note] = await _suggestions(ctx, kind="Note")
    assert note["ref_name"] == card
    assert result.error in note["note"]

    assert (await sync_values("SvCard", other, {"login": "petro"}, source=SRC)).error is None
    assert (await ctx.get_doc("SvCard", other))["login"] == "petro"


async def test_error_note_closes_once_the_document_is_fixed_by_hand(ctx, card, broken_cards):
    await ctx.db.bulk_update("SvCard", {"name": card}, {"code": "broken"})
    await sync_values("SvCard", card, {"login": "ivan"}, source=SRC, source_key="ivan")
    [note] = await _suggestions(ctx, kind="Note")

    # A person repaired the card and typed the login: nothing is left to write.
    await ctx.db.bulk_update("SvCard", {"name": card}, {"code": "1", "login": "ivan"})
    result = await sync_values("SvCard", card, {"login": "ivan"}, source=SRC, source_key="ivan")

    assert result.written == []
    assert (await ctx.db.get_doc("ChangeSuggestion", note["name"]))["status"] == "Outdated"


async def test_unknown_value_never_clears_an_owned_field(ctx, card):
    await sync_values("SvCard", card, {"login": "ivan"}, source=SRC)
    result = await sync_values("SvCard", card, {"login": None}, source=SRC)
    assert result.written == []
    assert (await ctx.get_doc("SvCard", card))["login"] == "ivan"


async def test_number_and_its_text_are_the_same_value(ctx, card):
    await sync_values("SvCard", card, {"login": "5"}, source=SRC)
    versions = len(await _versions(ctx, card))
    result = await sync_values("SvCard", card, {"login": 5}, source=SRC)
    assert result.written == []
    assert len(await _versions(ctx, card)) == versions


async def test_changed_groups_outdate_the_old_suggestion(ctx, card):
    await sync_values("SvCard", card, {"status": "Dismissed"}, source=SRC)
    await sync_values(
        "SvCard",
        card,
        {"status": "Dismissed", "dismissal_date": "2026-11-30"},
        source=SRC,
        groups=[("status", "dismissal_date")],
    )
    statuses = {s["fields"]: s["status"] for s in await _suggestions(ctx)}
    assert statuses == {"status": "Outdated", "dismissal_date,status": "Open"}


async def test_create_suggestion_is_upserted_by_key(ctx, card):
    first = await suggest_create("SvCard", {"code": "9"}, source=SRC, source_key="new-9")
    again = await suggest_create("SvCard", {"code": "9"}, source=SRC, source_key="new-9")
    assert first and again
    assert first.name == again.name
    assert (first.new, again.new) == (True, False)  # a sync counts only the new one
    [s] = await _suggestions(ctx, kind="Create")
    assert (s["ref_name"], s["proposed_value"]) == (None, {"code": "9"})


async def test_dismissed_note_returns_only_with_new_text(ctx, card):
    opened = await suggest_note("SvCard", card, source=SRC, source_key="gone", note="Login gone")
    assert opened
    await ctx.save_doc("ChangeSuggestion", opened.name, {"status": "Rejected"})

    await suggest_note("SvCard", card, source=SRC, source_key="gone", note="Login gone")
    assert [x["status"] for x in await _suggestions(ctx, kind="Note")] == ["Rejected"]

    await suggest_note("SvCard", card, source=SRC, source_key="gone", note="Login renamed")
    assert [x["status"] for x in await _suggestions(ctx, kind="Note")] == ["Rejected", "Open"]


async def test_sweep_outdates_unseen_keys(ctx, card):
    await sync_values("SvCard", card, {"position": "Head"}, source=SRC, source_key="ivan")
    gone = await suggest_note("SvCard", None, source=SRC, source_key="x", note="Ambiguous")
    assert gone
    await ctx.save_doc("ChangeSuggestion", gone.name, {"status": "Rejected"})

    closed = await sweep_suggestions(SRC, {"ivan"})

    assert closed == 1
    statuses = {s["source_key"]: s["status"] for s in await _suggestions(ctx)}
    assert statuses == {"ivan": "Open", "x": "Outdated"}

    # The problem is back: the dismissed note shows again.
    await suggest_note("SvCard", None, source=SRC, source_key="x", note="Ambiguous")
    assert [s["status"] for s in await _suggestions(ctx, source_key="x")] == ["Outdated", "Open"]
