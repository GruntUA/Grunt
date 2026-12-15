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
        {"fieldname": "salary", "label": "Salary", "fieldtype": "Int"},
    ],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {"role": CLERK, "actions": ["read"], "match": "owner == user", "hidden_fields": ["salary"]},
    ],
}
# A DocType System Manager may not read (payroll-like).
SECRET = {
    "name": "SxSecret",
    "label": "SX Secret",
    "module": "core",
    "fields": [{"fieldname": "position", "label": "Position", "fieldtype": "Data"}],
    "permissions": [{"role": "Sx Payroll", "actions": ["read", "write"]}],
}


@pytest.fixture(autouse=True)
def sources():
    saved = dict(fs._REGISTRY)
    fs.register_field_sources(
        SRC,
        {
            "SxCard": {"position": "suggest", "salary": "suggest"},
            "SxSecret": {"position": "suggest"},
            "ChangeSuggestion": {},
        },
    )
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


async def test_system_manager_sees_every_suggestion(suggestions, ctx, db_session, engine):
    """Even on a DocType they may not read, and orphans of a removed DocType (#431)."""
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**SECRET, "__is_new": True})
    secret = (await ctx.new_doc("SxSecret", {"position": "Clerk"}))["name"]
    await sg.sync_values("SxSecret", secret, {"position": "Head"}, source=SRC)
    [on_secret] = await ctx.db.get_all(
        "ChangeSuggestion", filters={"ref_name": secret}, fields=["name"], limit=1
    )
    await ctx.set_value("ChangeSuggestion", suggestions["create"], "ref_doctype", "SxGone")
    await ctx.db._session().commit()

    admin = make_user("sm@example.com", roles=["System Manager"])
    assert await _visible(db_session, engine, admin) == {*suggestions.values(), on_secret["name"]}
    clerk = make_user("clerk@example.com", roles=[CLERK])
    # the orphan create suggestion - not through the All rule
    assert await _visible(db_session, engine, clerk) == {suggestions[k] for k in ("mine", "note")}


async def test_hidden_fields_of_the_target_are_not_read(suggestions, ctx, db_session, engine):
    mine = (await ctx.db.get_doc("ChangeSuggestion", suggestions["mine"]))["ref_name"]
    await sg.sync_values("SxCard", mine, {"salary": 900}, source=SRC)
    [on_salary] = await ctx.db.get_all(
        "ChangeSuggestion", filters={"fields": "salary"}, fields=["name"], limit=1
    )
    created = await sg.suggest_create(
        "SxCard", {"title": "Pay", "salary": 700}, source=SRC, source_key="pay"
    )
    noted = await sg.suggest_create(
        "SxCard", {"title": "Raise", "salary": 800}, source=SRC, source_key="raise",
        note="Salary is 800",
    )  # fmt: skip
    assert created and noted
    await ctx.db._session().commit()

    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        doc = await grunt.get_doc("ChangeSuggestion", noted.name)
        assert doc.note is None and doc.proposed_value == {"title": "Raise"}
        doc = await grunt.get_doc("ChangeSuggestion", created.name)
        assert doc.proposed_value == {"title": "Pay"}
        rows = {
            r["name"]: r
            for r in await grunt.get_list(
                "ChangeSuggestion", fields=["name", "ref_doctype", "fields", "proposed_value"]
            )
        }
        assert rows[created.name]["proposed_value"] == {"title": "Pay"}
        # the target not asked for: looked up by name
        bare = {
            r["name"]: r
            for r in await grunt.get_list("ChangeSuggestion", fields=["name", "proposed_value"])
        }
        assert bare[created.name]["proposed_value"] == {"title": "Pay"}
        # neither target nor name to look it up: no value, no note
        row = {"proposed_value": {"salary": 1}, "note": "Salary is 900"}
        await sg.hide_target_fields(user=clerk.name, data=[row])
        assert row["proposed_value"] is None and row["note"] is None

        # a create suggestion's note may tell its hidden proposed value
        row = {"name": noted.name, "note": "Salary is 800"}
        await sg.hide_target_fields(user=clerk.name, data=[row])
        assert row["note"] is None
        row = {"name": suggestions["create"], "note": "Visible"}
        await sg.hide_target_fields(user=clerk.name, data=[row])
        assert row["note"] == "Visible"

        # a change to a hidden field is never read: see the test below
        assert on_salary["name"] not in rows

        # get_value: what the hook leaves
        value = await grunt.get_value("ChangeSuggestion", created.name, "proposed_value")
        assert value == {"title": "Pay"}

    admin = make_user("sm@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, admin):
        doc = await grunt.get_doc("ChangeSuggestion", created.name)
        assert doc.proposed_value == {"title": "Pay", "salary": 700}
        assert await grunt.get_value("ChangeSuggestion", on_salary["name"], "proposed_value")


async def test_a_change_to_a_hidden_field_is_not_readable(suggestions, ctx, db_session, engine):
    """``access_from_fields``: not listed, counted or opened - not even that it
    exists (#435). The document form skips it too; System Manager reads it."""
    mine = (await ctx.db.get_doc("ChangeSuggestion", suggestions["mine"]))["ref_name"]
    await sg.sync_values(
        "SxCard", mine, {"position": "Lead", "salary": 900}, source=SRC,
        groups=[("position", "salary")],
    )  # fmt: skip
    [row] = await ctx.db.get_all(
        "ChangeSuggestion", filters={"fields": "position,salary"}, fields=["name"], limit=1
    )
    both = row["name"]
    await ctx.db._session().commit()

    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        names = {r["name"] for r in await grunt.get_list("ChangeSuggestion", limit=100)}
        assert both not in names and suggestions["mine"] in names
        assert await grunt.count("ChangeSuggestion", respect_permissions=True) == len(names)
        by_kind = await grunt.aggregate("ChangeSuggestion", group_by="kind")
        assert sum(r["count"] for r in by_kind) == len(names)
        assert not await grunt.exists("ChangeSuggestion", {"name": both})
        with pytest.raises(HTTPException) as exc:
            await grunt.get_doc("ChangeSuggestion", both)
        assert exc.value.status_code in (403, 404)
        assert both not in {r["name"] for r in await sg.list_for("SxCard", mine)}

    admin = make_user("sm@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, admin):
        assert (await grunt.get_doc("ChangeSuggestion", both)).fields == "position,salary"
        assert both in {r["name"] for r in await grunt.get_list("ChangeSuggestion", limit=100)}


async def test_inspector_names_the_hidden_fields(suggestions, ctx, db_session, engine):
    from grunt.document.meta import Meta
    from grunt.metadata.registry import doctype_registry
    from grunt.permissions.explain import explain

    mine = (await ctx.db.get_doc("ChangeSuggestion", suggestions["mine"]))["ref_name"]
    await sg.sync_values("SxCard", mine, {"salary": 900}, source=SRC)
    await ctx.db._session().commit()
    [row] = await ctx.db.get_all(
        "ChangeSuggestion", filters={"fields": "salary"}, fields=["*"], limit=1
    )
    meta = await doctype_registry.get_meta("ChangeSuggestion")
    assert isinstance(meta, Meta)
    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        trace = await explain(clerk.name, meta, "read", dict(row))
    assert not trace["allowed"]
    [followed] = trace["followed"]
    assert followed["hidden_fields"] == ["salary"] and not followed["allowed"]


def test_names_none_of_matches_whole_names_only():
    from grunt.permissions.query import names_none_of
    from grunt.query.evaluate import matches

    expr = names_none_of("fields", {"salary"})
    shown = ["", None, "title", "title,position", "salary2", "base_salary", "salaryx,title"]
    named = ["salary", "salary,title", "title,salary", "title,salary,position", "SALARY"]
    assert all(matches(expr, {"fields": v}) for v in shown)
    assert not any(matches(expr, {"fields": v}) for v in named)


async def test_masked_fields_cannot_be_queried(suggestions, ctx, db_session, engine):
    """Which rows match would tell a masked value: no filter, sort, group,
    aggregate or search by values and notes - System Manager's included, whose
    values a target may hide too."""
    mine = (await ctx.db.get_doc("ChangeSuggestion", suggestions["mine"]))["ref_name"]
    # Not a run of hex digits: the search box still looks in ids (ref_name).
    note = "Raise zq"
    await sg.sync_values("SxCard", mine, {"salary": 900}, source=SRC, notes={"salary": note})
    await ctx.db._session().commit()
    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        assert sum(r["count"] for r in await grunt.aggregate("ChangeSuggestion", group_by="kind"))
        probes = [
            grunt.get_list("ChangeSuggestion", filters={"note__like": "%zq%"}),
            grunt.get_list("ChangeSuggestion", order_by="proposed_value"),
            grunt.get_list("ChangeSuggestion", filters={"current_value__is": "set"}),
            grunt.exists("ChangeSuggestion", {"note": note}),
            grunt.aggregate("ChangeSuggestion", group_by="note"),
            grunt.aggregate(
                "ChangeSuggestion", group_by="kind", aggregations={"x": "count(proposed_value)"}
            ),
        ]
        for probe in probes:
            with pytest.raises(HTTPException) as exc:
                await probe
            assert exc.value.status_code == 403
        # the search box skips the note (the title field)
        assert await grunt.get_list("ChangeSuggestion", search="zq") == []
    admin = make_user("sm@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, admin):
        for probe in (
            grunt.get_list("ChangeSuggestion", filters={"note__like": "%zq%"}),
            grunt.aggregate("ChangeSuggestion", group_by="note"),
        ):
            with pytest.raises(HTTPException) as exc:
                await probe
            assert exc.value.status_code == 403
        assert await grunt.get_list("ChangeSuggestion", search="zq") == []


async def test_note_on_the_suggestion_doctype_itself(suggestions, ctx, db_session, engine):
    """No document named: DocType level, past the reference-cycle guard."""
    note = await sg.suggest_note("ChangeSuggestion", None, source=SRC, source_key="cs", note="x")
    assert note
    await ctx.db._session().commit()
    clerk = make_user("clerk@example.com", roles=[CLERK])
    assert note.name in await _visible(db_session, engine, clerk)


async def test_inspector_shows_the_roles_whose_rules_decide(suggestions, ctx, db_session, engine):
    from grunt.document.meta import Meta
    from grunt.metadata.registry import doctype_registry
    from grunt.permissions.explain import explain

    meta = await doctype_registry.get_meta("ChangeSuggestion")
    assert isinstance(meta, Meta)
    doc = await ctx.db.get_doc("ChangeSuggestion", suggestions["other"])
    admin = make_user("sm@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, admin):
        trace = await explain(admin.name, meta, "read", dict(doc))
    assert trace["allowed"] and trace["own_rule_roles"] == ["System Manager"]
    by_role = {r["role"]: r["doc_ok"] for r in trace["rules"]}
    assert by_role == {"System Manager": True, "All": None}


async def test_masking_fails_closed(suggestions, monkeypatch):
    """A failing lookup leaves no value and no note behind - and is raised to be logged."""

    async def broken(*_args, **_kwargs):
        raise RuntimeError("meta lookup failed")

    monkeypatch.setattr(sg, "_hidden_on", broken)
    row = {"name": suggestions["mine"], "ref_doctype": "SxCard", "fields": "position",
           "proposed_value": {"position": "Head"}, "note": "n"}  # fmt: skip
    with pytest.raises(RuntimeError):
        await sg.hide_target_fields(user="clerk@example.com", data=[row])
    assert row["proposed_value"] is None and row["note"] is None


async def test_note_only_typed_read_is_masked_row_by_row(suggestions, ctx, db_session, engine):
    """``Cls.get_list(fields=["note"])``: the hook still knows each row (by a
    name the rows don't keep) - a note on a hidden field goes, the rest stay."""
    from grunt.integrations.doctypes.ChangeSuggestion.change_suggestion import ChangeSuggestion

    mine = (await ctx.db.get_doc("ChangeSuggestion", suggestions["mine"]))["ref_name"]
    await sg.sync_values("SxCard", mine, {"salary": 900}, source=SRC, notes={"salary": "900"})
    await ctx.db._session().commit()
    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        rows = await ChangeSuggestion.get_list(fields=["note"], limit=100)
    notes = [r.note for r in rows]
    assert "Check" in notes  # the note on the DocType: readable
    assert "900" not in notes and None in notes  # the one on salary: masked
    assert all("name" not in r.__dict__ for r in rows)


async def test_failing_mask_fails_the_read(suggestions, ctx, db_session, engine, monkeypatch):
    """Through the reader: a failing mask fails the read (#437) - neither the
    list nor the document goes out."""
    mine = (await ctx.db.get_doc("ChangeSuggestion", suggestions["mine"]))["ref_name"]
    await sg.sync_values("SxCard", mine, {"salary": 900}, source=SRC, notes={"salary": "900"})
    await ctx.db._session().commit()

    async def broken(*_args, **_kwargs):
        raise RuntimeError("meta lookup failed")

    monkeypatch.setattr(sg, "_hidden_on", broken)
    clerk = make_user("clerk@example.com", roles=[CLERK])
    async with grunt.context(db_session, engine, clerk):
        with pytest.raises(RuntimeError):
            await grunt.get_list(
                "ChangeSuggestion", fields=["name", "proposed_value", "note"], limit=100
            )
        with pytest.raises(RuntimeError):
            await grunt.get_doc("ChangeSuggestion", suggestions["mine"])


async def test_wildcard_typed_read_keeps_whole_rows(suggestions, ctx, db_session, engine):
    """``Cls.get_list(fields=["*"])``: the whole row, its name included."""
    from grunt.integrations.doctypes.ChangeSuggestion.change_suggestion import ChangeSuggestion

    admin = make_user("sm@example.com", roles=["System Manager"])
    async with grunt.context(db_session, engine, admin):
        rows = await ChangeSuggestion.get_list(fields=["*"], limit=100)
    assert {r.name for r in rows} == set(suggestions.values())
    assert all(r.kind and r.ref_doctype for r in rows)
