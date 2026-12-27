"""access_from: comments / tags / attachments follow the read access
of the document they belong to."""

import pytest
from fastapi import HTTPException

from tests.support import make_user

SECRET = {
    "name": "SecretCase",
    "label": "Secret Case",
    "module": "core",
    "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
    "permissions": [
        {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
        {"role": "Investigator", "actions": ["read"], "match": "owner == user"},
    ],
}


async def create_cases(ctx) -> tuple[str, str]:
    """Two SecretCase documents - ann's and another's - with comments and files."""
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**SECRET, "__is_new": True})
    mine = (await ctx.new_doc("SecretCase", {"title": "Mine"}))["name"]
    other = (await ctx.new_doc("SecretCase", {"title": "Other"}))["name"]
    await ctx.set_value("SecretCase", mine, "owner", "ann@example.com")
    for case in (mine, other):
        await ctx.new_doc(
            "Comment",
            {"reference_doctype": "SecretCase", "reference_id": case, "content": f"on {case}"},
        )
    await ctx.new_doc("File", {"file_name": "lib.txt", "content_hash": "a" * 64, "file_url": "/x"})
    await ctx.new_doc(
        "File",
        {
            "file_name": "evidence.txt",
            "content_hash": "b" * 64,
            "file_url": "/y",
            "attached_to_doctype": "SecretCase",
            "attached_to_id": other,
        },
    )
    await ctx.db._session().commit()
    return mine, other


@pytest.fixture
async def cases(ctx):
    return await create_cases(ctx)


def _ann():
    return make_user("ann@example.com", roles=["Investigator"])


@pytest.mark.asyncio
async def test_comment_list_shows_only_readable_documents(ctx, cases, db_session, engine):
    import grunt

    mine, _ = cases
    async with grunt.context(db_session, engine, _ann()):
        rows = await grunt.get_list("Comment", filters={"reference_doctype": "SecretCase"})
    assert [r["reference_id"] for r in rows] == [mine]


@pytest.mark.asyncio
async def test_comment_on_unreadable_document_is_forbidden(ctx, cases, db_session, engine):
    import grunt

    _, other = cases
    [row] = await ctx.db.get_all(
        "Comment", filters={"reference_id": other}, fields=["name"], limit=1
    )
    async with grunt.context(db_session, engine, _ann()):
        with pytest.raises(HTTPException) as exc:
            await grunt.get_doc("Comment", row["name"])
        assert exc.value.status_code == 403
        with pytest.raises(HTTPException):
            await grunt.new_doc(
                "Comment",
                {"reference_doctype": "SecretCase", "reference_id": other, "content": "hi"},
            )


@pytest.mark.asyncio
async def test_comment_on_readable_document_allowed(ctx, cases, db_session, engine):
    import grunt

    mine, _ = cases
    async with grunt.context(db_session, engine, _ann()):
        row = await grunt.new_doc(
            "Comment", {"reference_doctype": "SecretCase", "reference_id": mine, "content": "ok"}
        )
        assert (await grunt.get_doc("Comment", row.name)).content == "ok"


@pytest.mark.asyncio
async def test_unattached_files_follow_role_match(ctx, cases, db_session, engine):
    """A file pointing at nothing falls back to the role rule - only its owner."""
    import grunt

    async with grunt.context(db_session, engine, _ann()):
        await grunt.new_doc(
            "File", {"file_name": "own.txt", "content_hash": "d" * 64, "file_url": "/o"}
        )
        names = {r["file_name"] for r in await grunt.get_list("File", limit=100)}
    assert names == {"own.txt"}


@pytest.mark.asyncio
async def test_share_opens_the_comments_too(ctx, cases, db_session, engine):
    import grunt

    _, other = cases
    await ctx.new_doc(
        "User",
        {
            "name": "ann@example.com",
            "email": "ann@example.com",
            "first_name": "Ann",
            "last_name": "A",
        },
    )
    await ctx.new_doc(
        "SharedWith",
        {"reference_doctype": "SecretCase", "reference_id": other, "user": "ann@example.com"},
    )
    await ctx.db._session().commit()

    async with grunt.context(db_session, engine, _ann()):
        rows = await grunt.get_list("Comment", filters={"reference_doctype": "SecretCase"})
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_private_attachment_download_follows_document_access(ctx, cases, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import get_content

    mine, other = cases
    ids = {}
    for case in (mine, other):
        row = await ctx.new_doc(
            "File",
            {
                "file_name": f"{case}.txt",
                "content_hash": "c" * 64,  # no such blob stored
                "file_url": "/z",
                "is_public": False,
                "attached_to_doctype": "SecretCase",
                "attached_to_id": case,
            },
        )
        ids[case] = row["name"]
    await ctx.db._session().commit()

    async with grunt.context(db_session, engine, _ann()):
        with pytest.raises(HTTPException) as denied:
            await get_content(ids[other])
        assert denied.value.status_code == 403
        with pytest.raises(HTTPException) as allowed:
            await get_content(ids[mine])  # permitted — fails only on the missing blob
        assert allowed.value.status_code == 404


@pytest.mark.asyncio
async def test_pending_upload_stays_its_owners(ctx, cases, db_session, engine):
    """A file uploaded from a new form (the DocType, no document yet) points at
    nothing: a reader of the DocType doesn't get it - File has no
    ``access_from_doctype``."""
    import grunt

    pending = (
        await ctx.new_doc(
            "File",
            {
                "file_name": "draft.txt",
                "content_hash": "c" * 64,
                "file_url": "/z",
                "attached_to_doctype": "SecretCase",
            },
        )
    )["name"]
    await ctx.db._session().commit()
    async with grunt.context(db_session, engine, _ann()):
        rows = await grunt.get_list("File", fields=["name"], limit=100)
        assert pending not in {r["name"] for r in rows}
        with pytest.raises(HTTPException) as exc:
            await grunt.get_doc("File", pending)
        assert exc.value.status_code == 403
