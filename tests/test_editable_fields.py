"""Fields only some roles may change (``DocPermission.editable_fields``): the
roles listing a field there change it - its own ``read_only`` lifted in the form
- and for every other role it is read-only, a new document included (only the
default goes in).

Roles: ``Editor`` writes a page, ``view_count`` (``read_only`` in the DocType)
included; ``Author`` writes everything else. ``Both`` holds both roles.
"""

import pytest
from fastapi import HTTPException

from grunt.permissions.doc_perms import doc_permissions
from tests.support import make_user

PAGE = {
    "name": "EfPage",
    "label": "Ef Page",
    "module": "test",
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {
            "fieldname": "view_count",
            "label": "Views",
            "fieldtype": "Int",
            "read_only": True,
            "default": "0",
        },
    ],
    "permissions": [
        {
            "role": "Editor",
            "actions": ["read", "write", "create"],
            "editable_fields": ["view_count"],
        },
        {"role": "Author", "actions": ["read", "write", "create"]},
    ],
}

EDITOR = make_user("ed@x.com", roles=["Editor"])
AUTHOR = make_user("au@x.com", roles=["Author"])
BOTH = make_user("both@x.com", roles=["Author", "Editor"])


@pytest.fixture
async def page(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**PAGE, "__is_new": True})
    name = (await ctx.new_doc("EfPage", {"title": "Home", "view_count": 10}))["name"]
    await ctx.db._session().commit()
    return name


async def _as(user, call, db_session, engine):
    import grunt

    async with grunt.context(db_session, engine, user):
        return await call(grunt)


async def _refused(user, call, db_session, engine):
    with pytest.raises(HTTPException) as exc_info:
        await _as(user, call, db_session, engine)
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_a_listing_role_changes_the_field(page, db_session, engine):
    for user, value in ((EDITOR, 20), (BOTH, 30)):
        doc = await _as(user, lambda g: g.get_doc("EfPage", page), db_session, engine)
        saved = await _as(
            user,
            lambda g, doc=doc, value=value: g.save_doc(
                "EfPage", page, {**doc, "view_count": value}
            ),
            db_session,
            engine,
        )
        assert saved["view_count"] == value
    await _as(EDITOR, lambda g: g.set_value("EfPage", page, "view_count", 40), db_session, engine)


@pytest.mark.asyncio
async def test_other_roles_may_not(page, db_session, engine):
    doc = await _as(AUTHOR, lambda g: g.get_doc("EfPage", page), db_session, engine)
    await _refused(
        AUTHOR,
        lambda g: g.save_doc("EfPage", page, {"view_count": 999}),
        db_session,
        engine,
    )
    await _refused(
        AUTHOR, lambda g: g.set_value("EfPage", page, "view_count", 999), db_session, engine
    )
    # Sent back with the rest of the document, it is ignored: the stored value stays.
    saved = await _as(
        AUTHOR,
        lambda g: g.save_doc("EfPage", page, {**doc, "view_count": 999}),
        db_session,
        engine,
    )
    assert saved["view_count"] == 10
    doc = await _as(AUTHOR, lambda g: g.get_doc("EfPage", page), db_session, engine)
    # The rest stays editable; the same value sent back is fine.
    saved = await _as(
        AUTHOR,
        lambda g: g.save_doc("EfPage", page, {**doc, "title": "Start"}),
        db_session,
        engine,
    )
    assert (saved["title"], saved["view_count"]) == ("Start", 10)


@pytest.mark.asyncio
async def test_a_form_saves_over_a_counter_moved_meanwhile(page, db_session, engine):
    """The form loaded the page, then views were counted (a background job):
    saving the stale copy keeps the new count instead of refusing."""
    doc = await _as(AUTHOR, lambda g: g.get_doc("EfPage", page), db_session, engine)
    await _as(EDITOR, lambda g: g.set_value("EfPage", page, "view_count", 15), db_session, engine)
    saved = await _as(
        AUTHOR,
        lambda g: g.save_doc("EfPage", page, {**doc, "title": "Moved"}),
        db_session,
        engine,
    )
    assert (saved["title"], saved["view_count"]) == ("Moved", 15)


@pytest.mark.asyncio
async def test_a_new_document_takes_only_the_default_from_others(page, db_session, engine):
    created = await _as(
        AUTHOR,
        lambda g: g.new_doc("EfPage", {"title": "A", "view_count": 0}),
        db_session,
        engine,
    )
    assert created["view_count"] == 0
    await _refused(
        AUTHOR,
        lambda g: g.new_doc("EfPage", {"title": "B", "view_count": 5}),
        db_session,
        engine,
    )
    created = await _as(
        EDITOR,
        lambda g: g.new_doc("EfPage", {"title": "C", "view_count": 5}),
        db_session,
        engine,
    )
    assert created["view_count"] == 5


@pytest.mark.asyncio
async def test_form_gets_editable_and_read_only_fields(page, db_session, engine):
    async def perms(g):
        return await doc_permissions("EfPage", await g.get_doc("EfPage", page))

    editor = await _as(EDITOR, perms, db_session, engine)
    assert (editor["editable_fields"], editor["readonly_fields"]) == (["view_count"], [])
    author = await _as(AUTHOR, perms, db_session, engine)
    assert (author["editable_fields"], author["readonly_fields"]) == ([], ["view_count"])
    both = await _as(BOTH, perms, db_session, engine)
    assert (both["editable_fields"], both["readonly_fields"]) == (["view_count"], [])


@pytest.mark.asyncio
async def test_a_rule_without_write_lets_nobody_change_it(ctx, db_session, engine):
    # Reader's rule lists ``title`` but grants no write: ``title`` is closed
    # to Editor and Author too - and the DocType warns about it.
    from grunt.api.v1.meta import save_doctype
    from grunt.metadata.registry import doctype_registry
    from grunt.permissions.warnings import doctype_warnings

    reader = {"role": "Reader", "actions": ["read"], "editable_fields": ["title"]}
    closed = {**PAGE, "name": "EfClosed", "label": "Ef Closed"}
    closed["permissions"] = [*PAGE["permissions"], reader]
    await save_doctype(doctype_data={**closed, "__is_new": True})
    name = (await ctx.new_doc("EfClosed", {"title": "Home"}))["name"]
    await ctx.db._session().commit()

    await _refused(
        EDITOR, lambda g: g.set_value("EfClosed", name, "title", "X"), db_session, engine
    )
    meta = await doctype_registry.get_meta("EfClosed")
    codes = [w["code"] for w in await doctype_warnings(meta)]
    assert "editable_without_write" in codes


@pytest.mark.asyncio
async def test_unknown_field_is_refused_on_save(ctx):
    from grunt.api.v1.meta import save_doctype

    broken = {
        **PAGE,
        "name": "EfTypo",
        "label": "Ef Typo",
        "permissions": [
            {"role": "Editor", "actions": ["read", "write"], "editable_fields": ["veiw_count"]}
        ],
    }
    with pytest.raises(HTTPException) as exc_info:
        await save_doctype(doctype_data={**broken, "__is_new": True})
    assert exc_info.value.status_code == 422
    assert "veiw_count" in exc_info.value.detail


def test_studio_text_is_a_list():
    from grunt.metadata.permission import DocPermission

    row = DocPermission(role="Editor", editable_fields="a, b\nc")  # pyright: ignore[reportArgumentType]
    assert row.editable_fields == ["a", "b", "c"]
