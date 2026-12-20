"""``@me`` reaches the database: list filters on owner and Link-to-User fields (#484)."""

_TASK = {
    "name": "MeTask",
    "label": "Me Task",
    "module": "core",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {"fieldname": "assignee", "label": "Assignee", "fieldtype": "Link", "options": "User"},
    ],
}


async def test_me_filters_owner_and_user_links(ctx):
    from grunt.api.v1.meta import save_doctype
    from grunt.local import session_user

    await save_doctype(doctype_data={**_TASK, "__is_new": True})
    me = session_user()
    await ctx.new_doc("MeTask", {"title": "mine", "assignee": me})
    await ctx.new_doc("MeTask", {"title": "nobody's"})
    await ctx.db._session().commit()

    owned = await ctx.db.get_all("MeTask", filters={"owner": "@me"}, pluck="title")
    assigned = await ctx.get_list("MeTask", filters={"assignee": "@me"}, fields=["title"])

    assert sorted(owned) == ["mine", "nobody's"]
    assert [r["title"] for r in assigned] == ["mine"]
