"""Virtual DocTypes through the public facade: list, count, read, create,
update and delete go to the DocType's store, and the document events fire
around them just as for a table-backed DocType."""

from typing import Any

import pytest
from fastapi import HTTPException

from grunt.document.base import Document, load_document
from grunt.events import subscribe, unsubscribe
from grunt.query.query import Query
from grunt.store.base import DELETE, INSERT, UPDATE
from grunt.store.virtual import VirtualStore

DOCTYPE = "VirtualNote"

# The source of the notes - a dict standing in for an API or Redis.
NOTES: dict[str, dict[str, Any]] = {}


class _NotesStore(VirtualStore):
    capabilities = frozenset({INSERT, UPDATE, DELETE})

    async def rows(self, query: Query) -> list[dict[str, Any]]:
        return [dict(r) for r in NOTES.values()]

    async def insert(self, doc, *, input, user):
        row = {"name": doc["name"], "title": doc.get("title"), "rank": doc.get("rank") or 0}
        NOTES[row["name"]] = row
        return dict(row)

    async def update(self, name, doc, *, before, input, user):
        NOTES[name].update({"title": doc.get("title"), "rank": doc.get("rank")})
        return await self.output(NOTES[name])

    async def delete(self, name, *, before):
        NOTES.pop(name, None)


class _Notes(Document):
    store_class = _NotesStore


@pytest.fixture
async def notes(ctx):
    from grunt.api.v1.meta import save_doctype
    from grunt.document.registry import document_registry

    await save_doctype(
        doctype_data={
            "name": DOCTYPE,
            "label": "Virtual Note",
            "module": "core",
            "storage": "virtual",
            "search_fields": ["title"],
            "sort_field": "name",
            "sort_order": "desc",
            "fields": [
                {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
                {"fieldname": "rank", "label": "Rank", "fieldtype": "Int"},
            ],
            "__is_new": True,
        }
    )
    NOTES.clear()
    NOTES.update(
        {
            "a": {"name": "a", "title": "Alpha", "rank": 1},
            "b": {"name": "b", "title": "Beta", "rank": 2},
            "c": {"name": "c", "title": "Gamma", "rank": 3},
        }
    )
    document_registry.register(DOCTYPE, _Notes)
    try:
        yield NOTES
    finally:
        document_registry._controllers.pop(DOCTYPE, None)


@pytest.fixture
def events():
    seen: list[tuple[str, str | None]] = []

    @subscribe("test_virtual_events")
    async def _record(event: str, doctype: str, doc: Any = None, **kwargs: Any) -> None:
        if doctype == DOCTYPE:
            name = doc.get("name") or doc.get("id") if isinstance(doc, dict) else None
            seen.append((event, name))

    try:
        yield seen
    finally:
        unsubscribe("test_virtual_events")


@pytest.mark.asyncio
async def test_list_filters_searches_sorts_and_pages(ctx, notes):
    page = await ctx.get_list(DOCTYPE, order_by="rank", order="asc", limit=2)
    assert [r["name"] for r in page] == ["a", "b"]
    assert page.meta["total"] == 3

    assert [r["name"] for r in await ctx.get_list(DOCTYPE, filters={"rank__gte": 2})] == [
        "c",
        "b",
    ]
    assert [r["name"] for r in await ctx.get_list(DOCTYPE, search="gam")] == ["c"]


@pytest.mark.asyncio
async def test_count_comes_from_the_store(ctx, notes):
    from grunt.auth.doctypes.User.user import SYSTEM_USER
    from grunt.document.collection import count_documents

    assert await count_documents(ctx.get_session(), DOCTYPE, SYSTEM_USER.name) == 3
    assert await ctx.count(DOCTYPE, respect_permissions=True) == 3


@pytest.mark.asyncio
async def test_get_doc_reads_the_store(ctx, notes):
    assert (await ctx.get_doc(DOCTYPE, "b"))["title"] == "Beta"
    assert await ctx.find_doc(DOCTYPE, "missing") is None


@pytest.mark.asyncio
async def test_sidebar_opens_without_owner(ctx, notes):
    """A virtual row has no owner / modified_by - the sidebar must not 500."""
    from grunt.api.v1.document import meta as meta_api

    out = await meta_api.get_sidebar(doctype=DOCTYPE, doc_id="b")
    assert out["people"] == {}
    # The audit columns read as None - in a list too.
    row = (await ctx.get_list(DOCTYPE, filters={"name": "b"}))[0]
    assert (row.owner, row.modified_by, row.created_at) == (None, None, None)


@pytest.mark.asyncio
async def test_create_update_delete_go_to_the_store(ctx, notes, events):
    created = await ctx.new_doc(DOCTYPE, {"name": "d", "title": "Delta"})
    assert created["title"] == "Delta"
    assert notes["d"]["title"] == "Delta"

    updated = await ctx.save_doc(DOCTYPE, "d", {"title": "Delta 2"})
    assert updated["title"] == "Delta 2"
    assert notes["d"]["title"] == "Delta 2"

    await ctx.delete_doc(DOCTYPE, "d")
    assert "d" not in notes

    assert events == [
        ("before_save", "d"),
        ("after_insert", "d"),
        ("after_save", "d"),
        ("after_read", "d"),  # the answer to the create
        ("before_save", "d"),
        ("after_update", "d"),
        ("after_save", "d"),
        ("after_read", "d"),  # the answer to the save
        ("before_delete", "d"),
        ("after_delete", "d"),
    ]


@pytest.mark.asyncio
async def test_document_instance_methods_work_for_virtual(ctx, notes):
    doc = await load_document(DOCTYPE, "a")
    assert isinstance(doc, _Notes)
    assert doc.title == "Alpha"

    doc.title = "Alpha 2"
    await doc.save()
    assert notes["a"]["title"] == "Alpha 2"

    await doc.delete()
    assert "a" not in notes


@pytest.mark.asyncio
async def test_rename_is_refused(ctx, notes):
    with pytest.raises(HTTPException) as exc:
        await ctx.rename_doc(DOCTYPE, "a", "z")
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_bulk_delete_goes_to_the_store(ctx, notes):
    await ctx.bulk_delete_docs(DOCTYPE, ["a", "b"])
    assert set(notes) == {"c"}


@pytest.mark.asyncio
async def test_backup_refuses_create_and_update(ctx):
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("Backup", {"name": "x"})
    assert exc.value.status_code == 405


@pytest.mark.asyncio
async def test_doctype_document_round_trip(ctx, db_session):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(
        doctype_data={
            "name": "RoundTripItem",
            "label": "Round Trip",
            "module": "core",
            "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
            "__is_new": True,
        }
    )
    doc = await ctx.get_doc("DocType", "RoundTripItem")
    doc["label"] = "Round Trip 2"
    saved = await ctx.save_doc("DocType", "RoundTripItem", doc)
    assert saved["label"] == "Round Trip 2"
    assert (await ctx.get_doc("DocType", "RoundTripItem"))["label"] == "Round Trip 2"

    names = [r["name"] for r in await ctx.get_list("DocType", search="Round Trip 2")]
    assert names == ["RoundTripItem"]

    await ctx.delete_doc("DocType", "RoundTripItem")
    assert await ctx.find_doc("DocType", "RoundTripItem") is None


@pytest.mark.asyncio
async def test_unsupported_write_explains_itself(ctx):
    from grunt.backups.doctypes.Backup.backup import BackupStore
    from grunt.i18n import _

    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("Backup", {"name": "x"})
    assert exc.value.detail == _(BackupStore.not_supported_message or "")


@pytest.mark.asyncio
async def test_row_level_match_filters_list_count_and_get(ctx, db_session, engine):
    import grunt
    from grunt.api.v1.meta import save_doctype
    from grunt.document.registry import document_registry
    from tests.support import make_user

    await save_doctype(
        doctype_data={
            "name": "VirtualOwnedNote",
            "label": "Virtual Owned Note",
            "module": "core",
            "storage": "virtual",
            "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
            "permissions": [{"role": "Employee", "actions": ["read"], "match": "owner == user"}],
            "__is_new": True,
        }
    )
    await ctx.db._session().commit()
    NOTES.clear()
    NOTES.update(
        {
            "a": {"name": "a", "title": "Alice's", "owner": "alice@example.com"},
            "b": {"name": "b", "title": "Bob's", "owner": "bob@example.com"},
        }
    )
    document_registry.register("VirtualOwnedNote", _Notes)
    try:
        alice = make_user("alice@example.com", roles=["Employee"])
        async with grunt.context(db_session, engine, alice):
            rows = await grunt.get_list("VirtualOwnedNote")
            assert [r["name"] for r in rows] == ["a"]
            assert rows.meta["total"] == 1
            assert await grunt.count("VirtualOwnedNote", respect_permissions=True) == 1
            assert (await grunt.get_doc("VirtualOwnedNote", "a")).title == "Alice's"
            with pytest.raises(HTTPException) as exc:
                await grunt.get_doc("VirtualOwnedNote", "b")
            assert exc.value.status_code == 403
    finally:
        document_registry._controllers.pop("VirtualOwnedNote", None)


@pytest.mark.asyncio
async def test_shared_virtual_document_is_listed(ctx, db_session, engine):
    """A share is a ``Linked`` rule (``name`` among ``SharedWith`` rows): a
    virtual store resolves it through the SharedWith table, then filters in memory."""
    import grunt
    from grunt.api.v1.meta import save_doctype
    from grunt.document.registry import document_registry
    from tests.support import make_user

    await save_doctype(
        doctype_data={
            "name": "VirtualSharedNote",
            "label": "Virtual Shared Note",
            "module": "core",
            "storage": "virtual",
            "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
            "permissions": [{"role": "Employee", "actions": ["read"], "match": "owner == user"}],
            "__is_new": True,
        }
    )
    NOTES.clear()
    NOTES.update(
        {
            "a": {"name": "a", "title": "Alice's", "owner": "alice@example.com"},
            "b": {"name": "b", "title": "Bob's, shared", "owner": "bob@example.com"},
            "c": {"name": "c", "title": "Bob's", "owner": "bob@example.com"},
        }
    )
    document_registry.register("VirtualSharedNote", _Notes)
    try:
        # Her id is her email: the notes' owners are written that way.
        await ctx.new_doc(
            "User",
            {
                "name": "alice@example.com",
                "email": "alice@example.com",
                "first_name": "Alice",
                "last_name": "A",
            },
        )
        await ctx.new_doc(
            "SharedWith",
            {
                "reference_doctype": "VirtualSharedNote",
                "reference_id": "b",
                "user": "alice@example.com",
                "permission": "Read",
            },
        )
        await ctx.db._session().commit()

        alice = make_user("alice@example.com", roles=["Employee"])
        async with grunt.context(db_session, engine, alice):
            rows = await grunt.get_list("VirtualSharedNote", order_by="name", order="asc")
            assert [r["name"] for r in rows] == ["a", "b"]
            assert rows.meta["total"] == 2
    finally:
        document_registry._controllers.pop("VirtualSharedNote", None)


@pytest.mark.asyncio
async def test_raw_reads_come_from_the_store(ctx, notes):
    """``grunt.db`` reads go through the store too - no table needed."""
    import grunt

    beta = await grunt.db.get_doc(DOCTYPE, "b")
    assert beta is not None and beta["title"] == "Beta"
    assert await grunt.db.get_doc(DOCTYPE, "missing") is None
    assert await grunt.db.get_value(DOCTYPE, "c", "rank") == 3
    assert await grunt.db.count(DOCTYPE, {"rank__gte": 2}) == 2
    assert await grunt.db.exists(DOCTYPE, {"title": "Alpha"}) == "a"
    assert await grunt.db.get_all(DOCTYPE, order_by="rank", order="asc", pluck="name") == [
        "a",
        "b",
        "c",
    ]


@pytest.mark.asyncio
async def test_table_only_work_is_refused_clearly(ctx, notes):
    """What needs a SQL table answers with an error naming the DocType - not a
    crash on a table that isn't there."""
    import grunt
    from grunt.reports.engine import report_engine

    refused = {
        "set_value": lambda: grunt.db.set_value(DOCTYPE, "a", "title", "x"),
        "bulk_update": lambda: grunt.db.bulk_update(DOCTYPE, {"name": "a"}, {"title": "x"}),
        "delete": lambda: grunt.db.delete(DOCTYPE, {"name": "a"}),
        "insert_one": lambda: grunt.db.insert_one(DOCTYPE, {"name": "z"}),
        "aggregate": lambda: ctx.aggregate(DOCTYPE, group_by="title"),
        "report": lambda: report_engine._run_list_report(
            DOCTYPE,
            {"columns": [{"fieldname": "title", "label": "T"}]},
            {},
            ctx.get_user(),
            ctx.get_session(),
        ),
    }
    statuses: dict[str, int] = {}
    for what, call in refused.items():
        with pytest.raises(HTTPException) as exc:
            await call()
        statuses[what] = exc.value.status_code

    assert statuses == {
        "set_value": 422,
        "bulk_update": 422,
        "delete": 422,
        "insert_one": 422,
        "aggregate": 422,
        "report": 400,
    }
    assert NOTES["a"]["title"] == "Alpha"
