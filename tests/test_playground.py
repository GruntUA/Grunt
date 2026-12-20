"""DocType playground (#322): a document created and a list read as the REST
API would - with the validation errors keyed by field and what it would send -
and then all of it rolled back."""

import pytest
from fastapi import HTTPException

from grunt.db.commit import drain
from grunt.document import playground
from grunt.errors import ApplicationError
from grunt.i18n import use_language
from grunt.testkit import sent_tasks
from tests.support import make_user

pytestmark = pytest.mark.asyncio

ITEM_DT = {
    "name": "PlayItem",
    "label": "Play Item",
    "module": "core",
    "fields": [
        {"fieldname": "code", "label": "Code", "fieldtype": "Data", "required": True},
        {"fieldname": "qty", "label": "Qty", "fieldtype": "Int", "default": "5"},
    ],
    "permissions": [{"role": "System Manager", "actions": ["read", "write", "create"]}],
}


@pytest.fixture
def admin(db_session, engine):
    """A real administrator - the system user skips the required fields."""
    import grunt

    return grunt.context(db_session, engine, make_user(ADMIN, roles=["System Manager"]))


ADMIN = "admin@grunt.example.com"


@pytest.fixture
async def item(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**ITEM_DT, "__is_new": True})
    await ctx.db._session().commit()


async def _count(ctx, doctype: str) -> int:
    return (await ctx.get_list(doctype, limit=1)).meta["total"]


async def test_creates_and_lists_then_keeps_nothing(ctx, item, admin):
    await ctx.new_doc("PlayItem", {"code": "kept"})
    await ctx.db._session().commit()

    async with admin:
        report = await playground.run(
            "PlayItem",
            {"code": "trial"},
            {"filters": {"code__like": "tr%"}, "fields": ["name", "code", "qty"]},
        )

    doc = report["created"]["doc"]
    assert doc["code"] == "trial" and doc["qty"] == 5 and doc["owner"] != "system"
    rows = report["list"]["result"]["data"]
    assert [r["code"] for r in rows] == ["trial"]  # the trial document, filtered
    assert await _count(ctx, "PlayItem") == 1


async def test_a_refused_document_names_its_fields_and_the_list_still_runs(item, admin):
    async with admin:
        with use_language("en"):
            report = await playground.run("PlayItem", {"qty": 1}, {"filters": {"code": "x"}})

    error = report["created"]["error"]
    assert error["status"] == 422
    assert list(error["fields"]) == ["code"]
    assert report["list"]["result"]["data"] == []


async def test_a_filter_on_no_field_is_refused(item, admin):
    async with admin:
        report = await playground.run("PlayItem", {"code": "trial"}, {"filters": {"nope": 1}})

    assert "doc" in report["created"]  # the document is still tried out
    assert report["list"]["error"]["status"] == 422
    assert "nope" in report["list"]["error"]["message"]


async def test_a_bad_list_query_is_reported(ctx, item):
    report = await playground.run("PlayItem", None, {"fields": ["nope"], "order_by": "nope"})

    assert report["created"] is None
    assert report["list"]["error"]["status"] >= 400


async def test_reports_what_it_would_send_and_sends_nothing(ctx):
    await ctx.new_doc(
        "OutgoingWebhook",
        {
            "doctype_name": "ToDo",
            "event": "after_insert",
            "url": "https://hooks.example.com/todo",
            "is_enabled": True,
        },
    )
    await ctx.db._session().commit()
    await drain()
    todos, before = await _count(ctx, "ToDo"), len(sent_tasks)

    report = await playground.run("ToDo", {"description": "try me"})
    await drain()

    [hook] = report["effects"]
    assert hook["kind"] == "webhook" and "hooks.example.com/todo" in hook["text"]
    assert report["created"]["doc"]["priority"] == "Medium"
    assert await _count(ctx, "ToDo") == todos
    assert not [m for m in sent_tasks[before:] if m.task_name.endswith("outbox:deliver")]


async def test_only_doctypes_with_documents_of_their_own(ctx):
    with pytest.raises(ApplicationError):
        await playground.run("DocField", {})  # a child table
    with pytest.raises(ApplicationError):
        await playground.run("NoSuchDocType", {})


async def test_needs_the_right_to_manage_doctypes(db_session, engine):
    import grunt
    from grunt.api.v1.meta import try_doctype

    async with grunt.context(db_session, engine, make_user("plain@example.com", roles=[])):
        with pytest.raises(HTTPException) as exc:
            await try_doctype("ToDo", {"description": "x"})
    assert exc.value.status_code == 403
