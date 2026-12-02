"""A document's files: attaching takes write access, quick uploads are filed
into My files / Attachments / <DocType> / <document>, the form's «Files»
dialog lists, attaches and detaches them (grunt.storage.attachments)."""

import io

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from grunt.errors import APIError, ApplicationError
from grunt.storage import backends
from tests.support import make_user

ANN = "ann@example.com"
BOB = "bob@example.com"
DENIED = (ApplicationError, APIError)


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(backends, "_resolve_local_upload_dir", lambda site: str(tmp_path))


@pytest.fixture
async def memo(ctx):
    """``Memo``: everyone reads and creates, only the author writes."""
    from grunt.api.v1.meta import save_doctype

    for email, first in ((ANN, "Ann"), (BOB, "Bob")):
        await ctx.new_doc(
            "User", {"name": email, "email": email, "first_name": first, "last_name": "Test"}
        )
    await save_doctype(
        doctype_data={
            "name": "MemoRow",
            "label": "Memo Row",
            "module": "core",
            "is_child": True,
            "fields": [{"fieldname": "doc", "label": "Doc", "fieldtype": "Attach"}],
            "__is_new": True,
        }
    )
    await save_doctype(
        doctype_data={
            "name": "Memo",
            "label": "Memo",
            "module": "core",
            "title_field": "title",
            "fields": [
                {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
                {
                    "fieldname": "scan",
                    "label": "Scan",
                    "fieldtype": "Attach",
                    "quick_upload": True,
                },
                {"fieldname": "rows", "label": "Rows", "fieldtype": "Table", "options": "MemoRow"},
            ],
            "permissions": [
                {"role": "All", "actions": ["read", "create"]},
                {"role": "All", "actions": ["write"], "match": "owner == user"},
            ],
            "__is_new": True,
        }
    )
    await ctx.db._session().commit()


def _as(email: str):
    return make_user(email, roles=["All"])


def _file(name: str, content: bytes = b"data") -> UploadFile:
    return UploadFile(
        file=io.BytesIO(content), filename=name, headers=Headers({"content-type": "text/plain"})
    )


async def _memo_of(db_session, engine, email: str, title: str = "Budget 2027") -> str:
    import grunt

    async with grunt.context(db_session, engine, _as(email)):
        doc = await grunt.new_doc("Memo", {"title": title})
        await db_session.commit()
    return str(doc.name)


async def _path(ctx, folder: str) -> list[str]:
    """Folder names from the space's home down to *folder*."""
    names = []
    current: str | None = folder
    while current:
        row = await ctx.db.get_doc("FileFolder", current)
        names.append(row["folder_name"])
        current = row["parent_folder"]
    return names[::-1]


# Attaching takes write access


@pytest.mark.asyncio
async def test_upload_to_a_document_needs_write_access(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(BOB)):  # reads Ann's memo, can't write it
        with pytest.raises(DENIED, match="attach|прикріплювати"):
            await upload(_file("spam.txt"), attached_to_doctype="Memo", attached_to_id=name)
    assert not await ctx.db.count("File", {"attached_to_id": name})


@pytest.mark.asyncio
async def test_upload_to_a_missing_document_is_refused(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    async with grunt.context(db_session, engine, _as(ANN)):
        with pytest.raises(DENIED, match="not found|не знайдено"):
            await upload(_file("a.txt"), attached_to_doctype="Memo", attached_to_id="nope")


@pytest.mark.asyncio
async def test_moving_own_file_onto_a_foreign_document_is_refused(
    ctx, memo, storage, db_session, engine
):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(BOB)):
        mine = await upload(_file("mine.txt"))
        with pytest.raises(DENIED, match="attach|прикріплювати"):
            await grunt.save_doc(
                "File", mine["id"], {"attached_to_doctype": "Memo", "attached_to_id": name}
            )


# Quick upload: My files / Attachments / <DocType> / <document>


@pytest.mark.asyncio
async def test_quick_upload_is_filed_under_attachments(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(ANN)):
        first = await upload(
            _file("a.txt"), attached_to_doctype="Memo", attached_to_id=name, auto_folder=True
        )
        second = await upload(
            _file("b.txt"), attached_to_doctype="Memo", attached_to_id=name, auto_folder=True
        )
    assert first["folder"] == second["folder"]
    assert await _path(ctx, first["folder"]) == ["Test Ann", "Вкладення", "Memo", "Budget 2027"]
    row = await ctx.db.get_doc("File", first["id"])
    assert (row["attached_to_doctype"], row["attached_to_id"]) == ("Memo", name)


@pytest.mark.asyncio
async def test_a_renamed_document_folder_is_still_found(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(ANN)):
        first = await upload(
            _file("a.txt"), attached_to_doctype="Memo", attached_to_id=name, auto_folder=True
        )
        await grunt.save_doc("FileFolder", first["folder"], {"folder_name": "Мій бюджет"})
        second = await upload(
            _file("b.txt"), attached_to_doctype="Memo", attached_to_id=name, auto_folder=True
        )
    assert second["folder"] == first["folder"]


@pytest.mark.asyncio
async def test_two_documents_with_one_title_get_two_folders(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    one = await _memo_of(db_session, engine, ANN, "Plan")
    two = await _memo_of(db_session, engine, ANN, "Plan")
    async with grunt.context(db_session, engine, _as(ANN)):
        a = await upload(
            _file("a.txt"), attached_to_doctype="Memo", attached_to_id=one, auto_folder=True
        )
        b = await upload(
            _file("b.txt"), attached_to_doctype="Memo", attached_to_id=two, auto_folder=True
        )
    assert (await _path(ctx, a["folder"]))[-1] == "Plan"
    assert (await _path(ctx, b["folder"]))[-1] == f"Plan ({two})"


@pytest.mark.asyncio
async def test_a_pending_quick_upload_moves_into_the_document_folder_on_save(
    ctx, memo, storage, db_session, engine
):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    async with grunt.context(db_session, engine, _as(ANN)):
        up = await upload(_file("scan.txt"), attached_to_doctype="Memo", auto_folder=True)
        assert await _path(ctx, up["folder"]) == ["Test Ann", "Вкладення", "Memo"]
        doc = await grunt.new_doc("Memo", {"title": "Invoice", "scan": up["url"]})
        await db_session.commit()

    row = await ctx.db.get_doc("File", up["id"])
    assert row["attached_to_id"] == str(doc.name)
    assert await _path(ctx, row["folder"]) == ["Test Ann", "Вкладення", "Memo", "Invoice"]


# The «Files» dialog: list, attach, detach


@pytest.mark.asyncio
async def test_document_files_mark_the_ones_in_fields(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import get_document_files, upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(ANN)):
        loose = await upload(_file("loose.txt"), attached_to_doctype="Memo", attached_to_id=name)
        scan = await upload(_file("scan.txt"), attached_to_doctype="Memo", attached_to_id=name)
        await grunt.save_doc("Memo", name, {"scan": scan["url"]})
        mine = await get_document_files("Memo", name)
    async with grunt.context(db_session, engine, _as(BOB)):
        theirs = await get_document_files("Memo", name)

    in_field = {i["name"]: i["in_field"] for i in mine["items"]}
    assert in_field == {loose["id"]: False, scan["id"]: True}
    assert mine["items"][0]["uploaded_by_name"] == "Test Ann"
    assert mine["can_attach"] is True
    assert theirs["can_attach"] is False and len(theirs["items"]) == 2


@pytest.mark.asyncio
async def test_detach_keeps_the_file_in_its_folder(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import detach, upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(ANN)):
        up = await upload(
            _file("a.txt"), attached_to_doctype="Memo", attached_to_id=name, auto_folder=True
        )
    async with grunt.context(db_session, engine, _as(BOB)):
        with pytest.raises(DENIED, match="attach|прикріплювати"):
            await detach(up["id"])
    async with grunt.context(db_session, engine, _as(ANN)):
        assert await detach(up["id"]) is True

    row = await ctx.db.get_doc("File", up["id"])
    assert row["attached_to_doctype"] is None and row["attached_to_id"] is None
    assert row["folder"] == up["folder"]


@pytest.mark.asyncio
async def test_a_file_in_a_field_is_not_detached(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import detach, upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(ANN)):
        up = await upload(_file("scan.txt"), attached_to_doctype="Memo", attached_to_id=name)
        await grunt.save_doc("Memo", name, {"scan": up["url"]})
        with pytest.raises(DENIED, match="field|полі"):
            await detach(up["id"])


@pytest.mark.asyncio
async def test_attach_takes_only_own_free_files(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import attach, upload

    name = await _memo_of(db_session, engine, ANN)
    other = await _memo_of(db_session, engine, ANN, "Other")
    async with grunt.context(db_session, engine, _as(BOB)):
        bobs = await upload(_file("bob.txt"))
    async with grunt.context(db_session, engine, _as(ANN)):
        mine = await upload(_file("mine.txt"))
        taken = await upload(_file("taken.txt"), attached_to_doctype="Memo", attached_to_id=other)

        assert await attach(mine["id"], "Memo", name) is True
        with pytest.raises(DENIED, match="own|власні"):
            await attach(bobs["id"], "Memo", name)
        with pytest.raises(DENIED, match="another document|іншому документу"):
            await attach(taken["id"], "Memo", name)

    assert await ctx.db.get_value("File", mine["id"], "attached_to_id") == name


@pytest.mark.asyncio
async def test_a_file_in_a_child_row_is_not_detached(ctx, memo, storage, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import detach, get_document_files, upload

    name = await _memo_of(db_session, engine, ANN)
    async with grunt.context(db_session, engine, _as(ANN)):
        up = await upload(_file("row.txt"), attached_to_doctype="Memo", attached_to_id=name)
        await grunt.save_doc("Memo", name, {"rows": [{"doc": up["url"]}]})
        listed = await get_document_files("Memo", name)
        with pytest.raises(DENIED, match="field|полі"):
            await detach(up["id"])
    assert [i["in_field"] for i in listed["items"]] == [True]


@pytest.mark.asyncio
async def test_the_uploader_cant_pull_a_file_out_of_a_document_they_cant_write(
    ctx, memo, storage, db_session, engine
):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    name = await _memo_of(db_session, engine, ANN)
    # Bob's own file, bound to Ann's memo (as a save of hers would claim it).
    async with grunt.context(db_session, engine, _as(BOB)):
        bobs = await upload(_file("bob.txt"))
    await ctx.db.set_value(
        "File", bobs["id"], {"attached_to_doctype": "Memo", "attached_to_id": name}
    )
    async with grunt.context(db_session, engine, _as(BOB)):
        with pytest.raises(DENIED, match="attach|прикріплювати"):
            await grunt.save_doc(
                "File", bobs["id"], {"attached_to_doctype": None, "attached_to_id": None}
            )
    assert await ctx.db.get_value("File", bobs["id"], "attached_to_id") == name


@pytest.mark.asyncio
async def test_moving_a_file_in_a_field_to_another_document_is_refused(
    ctx, memo, storage, db_session, engine
):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    one = await _memo_of(db_session, engine, ANN)
    two = await _memo_of(db_session, engine, ANN, "Other")
    async with grunt.context(db_session, engine, _as(ANN)):
        up = await upload(_file("scan.txt"), attached_to_doctype="Memo", attached_to_id=one)
        await grunt.save_doc("Memo", one, {"scan": up["url"]})
        with pytest.raises(DENIED, match="field|полі"):
            await grunt.save_doc("File", up["id"], {"attached_to_id": two})
        loose = await upload(_file("loose.txt"), attached_to_doctype="Memo", attached_to_id=one)
        await grunt.save_doc("File", loose["id"], {"attached_to_id": two})
    assert await ctx.db.get_value("File", loose["id"], "attached_to_id") == two
