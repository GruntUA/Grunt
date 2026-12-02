"""The registry of columns that hold a user (#357): every kind is found, the
count spots values that name no user, and no core field holds a user unregistered."""

import json
from pathlib import Path

import pytest
from sqlalchemy import insert

import grunt
from grunt.auth.user_refs import (
    DOC_REF_FIELDS,
    NOT_DOC_REF_FIELDS,
    NOT_USER_FIELDS,
    UserRef,
    count_user_refs,
    unregistered_doc_refs,
    unregistered_user_fields,
    user_references,
    user_refs_of,
)
from grunt.metadata.compiler import MULTI_LINK_TABLE
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import doctype_registry

CORE = Path(grunt.__file__).parent

TASK = {
    "name": "RefTask",
    "label": "Ref Task",
    "module": "core",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {"fieldname": "assignee", "label": "Assignee", "fieldtype": "Link", "options": "User"},
        {"fieldname": "watchers", "label": "Watchers", "fieldtype": "MultiLink", "options": "User"},
        {"fieldname": "role", "label": "Role", "fieldtype": "Link", "options": "Role"},
    ],
}


def _core_doctypes() -> list[DocType]:
    out = []
    for path in sorted(CORE.glob("**/doctypes/*/*.json")):
        data = json.loads(path.read_text())
        if isinstance(data, dict) and data.get("name") == path.parent.name:
            out.append(DocType.model_validate(data))
    return out


def test_no_core_field_holds_a_user_unregistered():
    """A field named like a user is a Link to User or listed as holding something
    else (``NOT_USER_FIELDS``)."""
    found = {dt.name: fields for dt in _core_doctypes() if (fields := unregistered_user_fields(dt))}
    assert found == {}


def test_the_lists_name_existing_fields():
    fields = {dt.name: {f.fieldname for f in dt.fields} for dt in _core_doctypes()}
    missing = [(dt, f) for dt, f in NOT_USER_FIELDS if f not in fields.get(dt, ())]
    assert missing == []


def test_no_core_document_reference_is_unregistered():
    """A Link to DocType is the DocType of a DynamicLink, one half of a pair in
    ``DOC_REF_FIELDS``, or listed as naming a DocType only."""
    found = {dt.name: fields for dt in _core_doctypes() if (fields := unregistered_doc_refs(dt))}
    assert found == {}


def test_the_doc_ref_lists_name_existing_fields():
    fields = {dt.name: {f.fieldname for f in dt.fields} for dt in _core_doctypes()}
    listed = [(dt, f) for dt, pairs in DOC_REF_FIELDS.items() for pair in pairs for f in pair]
    listed += list(NOT_DOC_REF_FIELDS)
    assert [(dt, f) for dt, f in listed if f not in fields.get(dt, ())] == []


def test_a_data_field_named_like_a_user_is_reported():
    dt = DocType.model_validate(
        {
            **TASK,
            "fields": [
                *TASK["fields"],
                {"fieldname": "approved_by", "label": "Approved by", "fieldtype": "Data"},
                {"fieldname": "max_users", "label": "Max users", "fieldtype": "Int"},
            ],
        }
    )
    assert unregistered_user_fields(dt) == ["approved_by"]


@pytest.fixture
async def task(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**TASK, "__is_new": True})
    await ctx.db._session().commit()
    return await doctype_registry.get("RefTask")


@pytest.mark.asyncio
async def test_refs_of_a_doctype(task):
    assert user_refs_of(task) == [
        UserRef("RefTask", "owner", "standard"),
        UserRef("RefTask", "modified_by", "standard"),
        UserRef("RefTask", "assignee", "link"),
        UserRef("RefTask", "watchers", "multilink"),
    ]


@pytest.mark.asyncio
async def test_site_refs_cover_core_and_log_fields(task):
    refs = set(await user_references())
    assert UserRef("ToDo", "assigned_to", "link") in refs
    assert UserRef("DocVersion", "user", "link") in refs
    assert UserRef("RefTask", "watchers", "multilink") in refs
    assert not any(r.doctype == "User" and r.field == "email" for r in refs)


@pytest.mark.asyncio
async def test_count_spots_values_that_name_no_user(task, ctx, db_session):
    alice = (
        await ctx.new_doc(
            "User", {"email": "alice@example.com", "first_name": "A", "last_name": "L"}
        )
    )["name"]
    await ctx.new_doc("RefTask", {"title": "known", "assignee": alice})
    await ctx.new_doc("RefTask", {"title": "none"})
    gone = (await ctx.new_doc("RefTask", {"title": "gone", "assignee": alice}))["name"]
    await ctx.db.set_value("RefTask", gone, {"assignee": "gone@example.com"})
    await db_session.execute(
        insert(MULTI_LINK_TABLE).values(
            parent_doctype="RefTask",
            parent_name=gone,
            parent_field="watchers",
            idx=0,
            link_doctype="User",
            link_name="ghost@example.com",
        )
    )
    await db_session.commit()

    refs = [UserRef("RefTask", "assignee", "link"), UserRef("RefTask", "watchers", "multilink")]
    assignee, watchers = await count_user_refs(db_session, refs)
    assert (assignee.rows, assignee.unknown_count, assignee.unknown) == (
        2,
        1,
        ("gone@example.com",),
    )
    assert (watchers.rows, watchers.unknown) == (1, ("ghost@example.com",))
