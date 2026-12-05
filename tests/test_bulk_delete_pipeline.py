"""A bulk delete runs every document through the delete pipeline (#416).

Same checks and side effects as N single deletes - ``match``-restricted
permissions, controller and app hooks, ``after_delete`` subscribers (the
trash bin, follows, the activity log) - only the writes are batched. A
document refused by a check stays, with its partial changes rolled back.
"""

import pytest

from grunt import hooks
from grunt.document.guards import _GUARDS, register_write_guard
from grunt.errors import throw
from tests.support import make_user

pytestmark = pytest.mark.asyncio

OWN = "Bd Own"

ITEM_DT = {
    "name": "BdItem",
    "label": "Bd Item",
    "module": "core",
    "title_field": "title",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {"fieldname": "rows", "label": "Rows", "fieldtype": "Table", "options": "BdItemRow"},
    ],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {
            "role": OWN,
            "actions": ["read", "write", "create", "delete"],
            "match": "owner == user",
        },
    ],
}
ROW_DT = {
    "name": "BdItemRow",
    "label": "Bd Item Row",
    "module": "core",
    "is_child": True,
    "fields": [{"fieldname": "label", "label": "Label", "fieldtype": "Data"}],
}


@pytest.fixture
async def items(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**ROW_DT, "__is_new": True})
    await save_doctype(doctype_data={**ITEM_DT, "__is_new": True})
    await ctx.db._session().commit()


@pytest.fixture
def captured():
    """Events of the bus as app hooks see them: ``(event, doc id, bulk)``."""
    seen: list[tuple[str, str, bool]] = []

    async def capture(event: str, doc: dict, bulk: bool = False) -> None:
        seen.append((event, str(doc["name"]), bulk))

    for event in ("before_delete", "after_delete"):
        hooks.on_doc("BdItem", event)(capture)
    yield seen
    for event in ("before_delete", "after_delete"):
        hooks.DOC_EVENT_REGISTRY["BdItem"][event] = [
            h for h in hooks.DOC_EVENT_REGISTRY["BdItem"][event] if h["handler"] is not capture
        ]


async def _item(ctx, title: str, *labels: str) -> str:
    doc = await ctx.new_doc("BdItem", {"title": title, "rows": [{"label": x} for x in labels]})
    return doc["name"]


async def _commit(ctx) -> None:
    await ctx.db._session().commit()


async def test_fires_events_for_every_document(ctx, items, captured):
    a, b = await _item(ctx, "A"), await _item(ctx, "B")
    await _commit(ctx)

    deleted, errors = await ctx.bulk_delete_docs("BdItem", [a, b])
    await _commit(ctx)

    assert (deleted, errors) == (2, [])
    assert captured == [
        ("before_delete", a, False),
        ("before_delete", b, False),
        ("after_delete", a, True),
        ("after_delete", b, True),
    ]


async def test_snapshots_into_trash_with_child_rows(ctx, items):
    a = await _item(ctx, "Snap", "x", "y")
    await _commit(ctx)

    await ctx.bulk_delete_docs("BdItem", [a])
    await _commit(ctx)

    snaps = await ctx.get_list(
        "DeletedDocument", filters={"deleted_doctype": "BdItem", "deleted_name": a}
    )
    assert len(snaps) == 1
    assert {r["label"] for r in snaps[0]["data"]["rows"]} == {"x", "y"}


async def test_one_activity_entry_per_document(ctx, items):
    a, b = await _item(ctx, "A"), await _item(ctx, "B")
    await _commit(ctx)

    await ctx.bulk_delete_docs("BdItem", [a, b])
    await _commit(ctx)

    entries = await ctx.db.get_all(
        "ActivityLog",
        filters={"ref_doctype": "BdItem", "action": "Delete"},
        pluck="doc_id",
        limit=None,
    )
    assert sorted(entries) == sorted([a, b])


async def test_drops_follows(ctx, items):
    from grunt.activity.follow import follow
    from grunt.local import require_session_user

    a = await _item(ctx, "Followed")
    assert await follow(require_session_user(), "BdItem", a)
    await _commit(ctx)

    await ctx.bulk_delete_docs("BdItem", [a])
    await _commit(ctx)

    assert not await ctx.db.exists("DocFollow", {"reference_doctype": "BdItem", "reference_id": a})


async def test_match_restricted_delete_keeps_others_documents(ctx, items, db_session, engine):
    foreign = await _item(ctx, "Foreign")
    await _commit(ctx)

    async with ctx.context(db_session, engine, make_user("own@example.com", [OWN])):
        mine = await _item(ctx, "Mine")
        deleted, errors = await ctx.bulk_delete_docs("BdItem", [mine, foreign])
    await _commit(ctx)

    assert deleted == 1
    assert [e.split(":")[0] for e in errors] == [foreign]
    assert not await ctx.db.exists("BdItem", mine)
    assert await ctx.db.exists("BdItem", foreign)


async def test_refused_document_stays_and_rolls_back(ctx, items, db_session, engine):
    keep, gone = await _item(ctx, "Keep", "k"), await _item(ctx, "Gone", "g")
    await _commit(ctx)

    async def refuse(action, doctype, existing, changes, user) -> None:
        if doctype == "BdItem" and existing["name"] == keep:
            await ctx.db.set_value("BdItem", keep, "title", "Changed")
            throw("Kept on purpose")

    register_write_guard(refuse)  # the system user is never guarded
    try:
        async with ctx.context(db_session, engine, make_user("sm@example.com", ["System Manager"])):
            deleted, errors = await ctx.bulk_delete_docs("BdItem", [keep, gone])
        await _commit(ctx)
    finally:
        _GUARDS.remove(refuse)

    assert deleted == 1
    assert errors == [f"{keep}: Kept on purpose"]
    assert not await ctx.db.exists("BdItem", gone)
    kept = await ctx.get_doc("BdItem", keep)
    assert kept["title"] == "Keep"
    assert [r["label"] for r in kept["rows"]] == ["k"]


async def test_survivor_is_not_deleted_on_replace(ctx, items):
    a, survivor = await _item(ctx, "A"), await _item(ctx, "Survivor")
    await _commit(ctx)

    deleted, errors = await ctx.bulk_delete_docs("BdItem", [a, survivor], replace_with=survivor)
    await _commit(ctx)

    assert deleted == 1
    assert [e.split(":")[0] for e in errors] == [survivor]
    assert await ctx.db.exists("BdItem", survivor)


async def test_delete_all_skips_refused_documents(ctx, items, db_session, engine, monkeypatch):
    """Refused documents stay at the top of the list: later batches skip them
    instead of stopping (or reporting them again)."""
    from contextlib import asynccontextmanager

    from grunt.document import bulk_ops

    refused = [await _item(ctx, f"Refused {i}") for i in range(2)]
    others = [await _item(ctx, f"Other {i}") for i in range(3)]
    await _commit(ctx)

    async def refuse(action, doctype, existing, changes, user) -> None:
        if doctype == "BdItem" and existing["name"] in refused:
            throw("Kept on purpose")

    @asynccontextmanager
    async def _session():
        yield db_session

    sent: list[dict] = []

    class _Manager:
        async def send_to_user(self, _user: str, message: dict) -> None:
            sent.append(message)

    monkeypatch.setattr(bulk_ops, "async_session_factory", _session)
    task = bulk_ops.BulkDeleteTask()
    monkeypatch.setattr(task, "_manager", _Manager())
    # Oldest first: the refused documents fill the first batch.
    real_get_list = bulk_ops.documents.get_list

    async def oldest_first(*args, **kwargs):
        return await real_get_list(*args, **{**kwargs, "order": "asc"})

    monkeypatch.setattr(bulk_ops.documents, "get_list", oldest_first)
    manager = make_user("sm@example.com", ["System Manager"])
    real_user_context = bulk_ops.user_context
    monkeypatch.setattr(
        bulk_ops,
        "user_context",
        lambda session, engine, _user: real_user_context(session, engine, manager),
    )

    register_write_guard(refuse)
    try:
        await task.run_delete_all(
            "BdItem",
            filters=None,
            search=None,
            user="sm@example.com",
            engine=engine,
            batch_size=2,
        )
    finally:
        _GUARDS.remove(refuse)

    done = sent[-1]["data"]
    assert done["deleted"] == 3
    assert sorted(e.split(":")[0] for e in done["errors"]) == sorted(refused)
    for name in others:
        assert not await ctx.db.exists("BdItem", name)
    for name in refused:
        assert await ctx.db.exists("BdItem", name)


async def test_duplicate_ids_delete_once(ctx, items):
    a = await _item(ctx, "Twice")
    await _commit(ctx)

    deleted, errors = await ctx.bulk_delete_docs("BdItem", [a, a])
    await _commit(ctx)

    assert (deleted, errors) == (1, [])
    entries = await ctx.db.get_all(
        "ActivityLog", filters={"ref_doctype": "BdItem", "action": "Delete"}, pluck="doc_id"
    )
    assert entries == [a]


async def test_failing_after_delete_fails_the_batch(ctx, items, monkeypatch):
    """Like a single delete: once the rows are gone, a failing ``after_delete``
    hook can't be reported per document - the whole batch rolls back."""
    from grunt.document.registry import document_registry

    a, b = await _item(ctx, "A"), await _item(ctx, "B")
    await _commit(ctx)

    controller = document_registry.get("BdItem")
    original = controller.after_delete

    async def after_delete(self) -> None:
        if self.data["name"] == b:
            throw("Broken hook")
        await original(self)

    monkeypatch.setattr(controller, "after_delete", after_delete)

    with pytest.raises(Exception, match="Broken hook"):
        await ctx.bulk_delete_docs("BdItem", [a, b])
    await ctx.db._session().rollback()

    assert await ctx.db.exists("BdItem", a)
    assert await ctx.db.exists("BdItem", b)
