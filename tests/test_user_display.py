"""How users are shown (#357): one resolver turns ids into full names for every
page - lists, pickers, print, exports, dashboards - whoever is looking."""

import pytest

import grunt
from grunt.auth.user_display import (
    UserDisplay,
    name_user_columns,
    resolve_users,
    user_columns,
    user_name,
)
from grunt.metadata.registry import doctype_registry
from tests.support import make_user


@pytest.fixture
async def people(ctx) -> dict[str, str]:
    """Two accounts with generated ids - ``{"ann": id, "bob": id}``."""
    out = {}
    for key, first in (("ann", "Ann"), ("bob", "Bob")):
        doc = await ctx.new_doc(
            "User",
            {"email": f"{key}@example.com", "first_name": first, "last_name": "Test"},
        )
        out[key] = doc["name"]
    await ctx.db._session().commit()
    return out


def _as(user_id: str, email: str):
    return make_user(email, name=user_id)


@pytest.mark.asyncio
async def test_ids_resolve_to_names_service_users_and_unknowns(people):
    ann = people["ann"]
    assert "@" not in ann  # a generated id, not the email

    found = await resolve_users([ann, "system", "guest", "gone-id", "", None])

    assert found[ann] == UserDisplay(id=ann, name="Test Ann", email="ann@example.com")
    assert found["system"].name == "Система"
    assert found["guest"].name == "Гість"
    assert found["gone-id"] == UserDisplay(id="gone-id", name="gone-id")
    assert set(found) == {ann, "system", "guest", "gone-id"}
    assert await user_name(None) == ""


@pytest.mark.asyncio
async def test_anyone_signed_in_sees_others_names(people, db_session, engine):
    """``User`` rows are each one's own to read - names are everyone's to see."""
    from grunt.auth.user_api import users_display_api
    from grunt.document.titles import resolve_reference_titles

    ann, bob = people["ann"], people["bob"]
    async with grunt.context(db_session, engine, _as(bob, "bob@example.com")):
        shown = await users_display_api(ids=[ann])
        titles = await resolve_reference_titles([("User", ann)])

    assert shown[ann]["name"] == "Test Ann"
    assert shown[ann]["email"] == "ann@example.com"
    assert titles[("User", ann)] == "Test Ann"


@pytest.mark.asyncio
async def test_a_person_is_picked_by_name_or_email(people, db_session, engine):
    """A filter / Link to User offers people to pick - any signed-in user may
    search the directory (the picker's ``select``), not only their own row."""
    from grunt.api.v1.document.links import link_search

    ann, bob = people["ann"], people["bob"]
    async with grunt.context(db_session, engine, _as(bob, "bob@example.com")):
        by_name = await link_search(doctype="User", search="Ann")
        by_email = await link_search(doctype="User", search="ann@example")

    assert [(i["id"], i["title"]) for i in by_name] == [(ann, "Test Ann")]
    assert [i["id"] for i in by_email] == [ann]


@pytest.mark.asyncio
async def test_exports_name_user_columns(people):
    todo = await doctype_registry.get("ToDo")
    rows = [
        {"name": "T1", "owner": people["ann"], "assigned_to": people["bob"], "description": "x"},
        {"name": "T2", "owner": "system", "assigned_to": None, "description": "y"},
    ]

    cols = user_columns(todo.fields, rows[0].keys())
    await name_user_columns(rows, cols)

    assert sorted(cols) == ["assigned_to", "owner"]
    assert rows[0]["owner"] == "Test Ann"
    assert rows[0]["assigned_to"] == "Test Bob"
    assert rows[1]["owner"] == "Система"
    assert rows[1]["assigned_to"] is None


@pytest.mark.asyncio
async def test_dashboard_groups_by_user_show_names(people):
    from grunt.reports.widget_compute import _group_titles

    meta = await doctype_registry.get_meta("ToDo")
    ann, bob = people["ann"], people["bob"]

    by_owner = await _group_titles(meta, "owner", [ann, None])
    by_link = await _group_titles(meta, "assigned_to", [bob])
    plain = await _group_titles(meta, "status", ["Open"])

    assert by_owner == {ann: "Test Ann"}
    assert by_link == {bob: "Test Bob"}
    assert plain == {}


@pytest.mark.asyncio
async def test_print_shows_the_owner_by_name(people):
    from grunt.print.renderer import render_print_html

    doc = await grunt.new_doc("ToDo", {"description": "Print me"})
    await grunt.db.set_value("ToDo", doc["name"], {"owner": people["ann"]})
    from grunt.document.api import documents

    saved = await documents.get_doc("ToDo", doc["name"])

    html = await render_print_html("ToDo", saved)

    assert "Test Ann" in html
    assert people["ann"] not in html


@pytest.mark.asyncio
async def test_export_grouped_by_a_person_keeps_namesakes_apart(ctx):
    """An HTML export grouped by owner: rows are grouped on the id, the name
    is only the label - two people with one name are two groups."""
    from grunt.api.v1.document.export import export_file

    ids = []
    for key in ("p1", "p2"):
        doc = await ctx.new_doc(
            "User", {"email": f"{key}@example.com", "first_name": "Petro", "last_name": "Test"}
        )
        ids.append(doc["name"])
    for owner in (*ids, ids[0]):
        todo = await ctx.new_doc("ToDo", {"description": f"by {owner}"})
        await ctx.set_value("ToDo", todo["name"], "owner", owner)
    await ctx.db._session().commit()

    response = await export_file("ToDo", fmt="html", fields="description", group_by="owner")
    html = bytes(response.body).decode()
    assert html.count('class="group-header"') == 2
    assert html.count("<strong>Test Petro</strong>") == 2
