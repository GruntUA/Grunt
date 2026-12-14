"""DocField.make_attachment_public: one field's files are public in a DocType
whose attachments stay private (a news cover beside internal scans)."""

import io

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from grunt.storage import backends
from tests.support import make_user

ANN = "ann@example.com"


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(backends, "_resolve_local_upload_dir", lambda site: str(tmp_path))


def _doctype(name, **extra):
    return {
        "name": name,
        "label": name,
        "module": "core",
        "fields": [
            {
                "fieldname": "cover",
                "label": "Cover",
                "fieldtype": "Attach",
                "make_attachment_public": True,
            },
            {"fieldname": "scan", "label": "Scan", "fieldtype": "Attach"},
        ],
        "permissions": [{"role": "All", "actions": ["read", "write", "create"]}],
        "__is_new": True,
        **extra,
    }


@pytest.fixture
async def doctypes(ctx):
    from grunt.api.v1.meta import save_doctype

    await ctx.new_doc("User", {"name": ANN, "email": ANN, "first_name": "Ann", "last_name": "Test"})
    await save_doctype(doctype_data=_doctype("MapNews"))
    await save_doctype(doctype_data=_doctype("MapSecret", force_private_attachments=True))
    await ctx.db._session().commit()


def _file(name: str) -> UploadFile:
    return UploadFile(
        file=io.BytesIO(b"data"), filename=name, headers=Headers({"content-type": "text/plain"})
    )


async def _save_with_files(doctype, db_session, engine):
    import grunt
    from grunt.storage.doctypes.File.file import upload

    async with grunt.context(db_session, engine, make_user(ANN, roles=["All"])):
        cover = await upload(_file("cover.txt"), attached_to_doctype=doctype)
        scan = await upload(_file("scan.txt"), attached_to_doctype=doctype)
        await grunt.new_doc(doctype, {"cover": cover["url"], "scan": scan["url"]})
        await db_session.commit()
    return cover["id"], scan["id"]


@pytest.mark.asyncio
async def test_the_field_publishes_its_file_only(ctx, doctypes, storage, db_session, engine):
    cover, scan = await _save_with_files("MapNews", db_session, engine)
    assert await ctx.db.get_value("File", cover, "is_public")
    assert not await ctx.db.get_value("File", scan, "is_public")


@pytest.mark.asyncio
async def test_force_private_doctype_wins(ctx, doctypes, storage, db_session, engine):
    cover, scan = await _save_with_files("MapSecret", db_session, engine)
    assert not await ctx.db.get_value("File", cover, "is_public")
    assert not await ctx.db.get_value("File", scan, "is_public")
