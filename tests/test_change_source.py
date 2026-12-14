"""A change made on behalf of an integration names its source in the version."""

import pytest

from grunt.document.versioning import version_service
from grunt.local import change_source, with_change_source

pytestmark = pytest.mark.asyncio

NOTE = {
    "name": "CsNote",
    "label": "CS Note",
    "module": "core",
    "track_changes": True,
    "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
    "permissions": [{"role": "System Manager", "actions": ["read", "write", "create", "delete"]}],
}


@pytest.fixture
async def note(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**NOTE, "__is_new": True})
    doc = await ctx.new_doc("CsNote", {"title": "v0"})
    await ctx.db._session().commit()
    return doc["name"]


async def _latest(ctx, name) -> dict:
    return (await version_service.get_versions(ctx.db._session(), "CsNote", name))[0]


async def test_version_records_source(ctx, note):
    with with_change_source("idoc"):
        await ctx.save_doc("CsNote", note, {"title": "v1"})
    assert (await _latest(ctx, note))["source"] == "idoc"


async def test_version_without_source(ctx, note):
    await ctx.save_doc("CsNote", note, {"title": "v1"})
    assert (await _latest(ctx, note))["source"] is None


async def test_source_resets_after_block():
    with with_change_source("idoc"):
        assert change_source() == "idoc"
    assert change_source() is None


async def test_timeline_version_names_the_source(ctx, note):
    from grunt.api.v1.document import history as history_api

    with with_change_source("idoc"):
        await ctx.save_doc("CsNote", note, {"title": "v1"})
    await ctx.db._session().commit()
    items = await history_api.get_timeline(doctype="CsNote", doc_id=note)
    [version] = [i for i in items if i["type"] == "version"]
    assert version["source"] == "idoc"
