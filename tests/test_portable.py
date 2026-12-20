"""A document as portable JSON and back (:mod:`grunt.document.portable`, #463),
and fixture loading finding existing records in one query (#461)."""

import pytest
from fastapi import HTTPException

_PARENT = {
    "name": "PtThing",
    "label": "Pt Thing",
    "module": "core",
    "autoname": "field:code",
    "masked_fields": ["pin"],
    "fields": [
        {"fieldname": "code", "label": "Code", "fieldtype": "Data", "required": True},
        {"fieldname": "title", "label": "Title", "fieldtype": "Data", "required": True},
        {"fieldname": "due", "label": "Due", "fieldtype": "Date"},
        {"fieldname": "at", "label": "At", "fieldtype": "Time"},
        {"fieldname": "qty", "label": "Qty", "fieldtype": "Int", "default": "3"},
        {"fieldname": "pin", "label": "PIN", "fieldtype": "Data"},
        {"fieldname": "pass", "label": "Pass", "fieldtype": "Password"},
        {"fieldname": "key_hash", "label": "Key hash", "fieldtype": "Data", "secret": True},
        {"fieldname": "rows", "label": "Rows", "fieldtype": "Table", "options": "PtThingRow"},
    ],
}

_CHILD = {
    "name": "PtThingRow",
    "label": "Pt Thing Row",
    "module": "core",
    "is_child": True,
    "fields": [
        {"fieldname": "label", "label": "Label", "fieldtype": "Data"},
        {"fieldname": "token", "label": "Token", "fieldtype": "Password"},
    ],
}


@pytest.fixture
async def pt_doctype(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**_CHILD, "__is_new": True})
    await save_doctype(doctype_data={**_PARENT, "__is_new": True})
    await ctx.db._session().commit()


async def test_to_portable_keeps_the_schema_only(ctx, pt_doctype):
    from grunt.document.portable import to_portable
    from grunt.metadata.registry import doctype_registry

    await ctx.new_doc(
        "PtThing",
        {
            "code": "a",
            "title": "A",
            "due": "2026-12-20",
            "pin": "1234",
            "pass": "p",
            "key_hash": "h",
            "rows": [{"label": "r", "token": "t"}],
        },
    )
    doc = await ctx.get_doc("PtThing", "a")
    meta = await doctype_registry.get_meta("PtThing")
    assert meta is not None

    out = await to_portable(meta, dict(doc))

    assert out == {
        "name": "a",
        "code": "a",
        "title": "A",
        "due": "2026-12-20",
        "qty": 3,
        "rows": [{"doctype": "PtThingRow", "label": "r"}],
    }


async def test_to_portable_leaves_out_a_secret_table(ctx, pt_doctype, monkeypatch):
    """A Table (or MultiLink) marked secret is left out whole, like any secret field."""
    from grunt.document.portable import to_portable
    from grunt.metadata.registry import doctype_registry

    meta = await doctype_registry.get_meta("PtThing")
    assert meta is not None
    rows = next(f for f in meta.doc.fields if f.fieldname == "rows")
    monkeypatch.setattr(rows, "secret", True)

    out = await to_portable(meta, {"name": "a", "code": "a", "rows": [{"label": "r"}]})

    assert out == {"name": "a", "code": "a"}


async def test_from_portable_insert_coerces_and_fills_defaults(ctx, pt_doctype):
    """ISO strings from JSON become dates/times, missing fields get defaults -
    the job the fixture loader's own coercion used to do."""
    from grunt.document.portable import from_portable

    action, _doc = await from_portable(
        "PtThing",
        # system columns and unknown keys from an old dump are left out
        {"name": "b", "code": "b", "title": "B", "due": "2026-01-02", "at": "09:30",
         "owner": "someone", "modified_at": "2020-01-01", "_seen": "[]", "doctype": "PtThing"},
    )  # fmt: skip

    assert action == "inserted"
    row = await ctx.db.get_value("PtThing", "b", ["due", "at", "qty", "owner"], as_dict=True)
    assert str(row["due"]) == "2026-01-02"
    assert str(row["at"]).startswith("09:30")
    assert row["qty"] == 3
    assert row["owner"] != "someone"


async def test_from_portable_upsert_chooses_by_existence(ctx, pt_doctype):
    from grunt.document.portable import from_portable

    assert (await from_portable("PtThing", {"code": "c", "title": "C"}, mode="upsert"))[0] == (
        "inserted"
    )
    action, _ = await from_portable("PtThing", {"name": "c", "title": "C2"}, mode="upsert")

    assert action == "updated"
    assert await ctx.db.get_value("PtThing", "c", "title") == "C2"


async def test_failed_upsert_update_raises_its_own_error(ctx, pt_doctype):
    """#460: no fallback to an insert that would hide the reason."""
    from grunt.document.portable import from_portable

    await from_portable("PtThing", {"code": "d", "title": "D"})
    await ctx.db._session().commit()

    with pytest.raises(HTTPException) as err:
        await from_portable("PtThing", {"name": "d", "title": ""}, mode="upsert")

    assert err.value.status_code == 422
    assert "title" in str(err.value.detail)
    assert await ctx.db.count("PtThing") == 1


async def test_fixture_batch_finds_existing_in_one_query(
    ctx, pt_doctype, db_session, engine, monkeypatch
):
    """#461: existing records are found by a query per chunk of names, not
    one ``exists`` per record."""
    import grunt.fixtures as fixtures
    from grunt.document.api import documents

    await ctx.new_doc("PtThing", {"code": "e1", "title": "old"})
    await db_session.commit()

    async def no_exists(*args, **kwargs):
        raise AssertionError("exists() per record")

    monkeypatch.setattr(documents, "exists", no_exists)
    monkeypatch.setattr(fixtures, "_NAMES_PER_QUERY", 2)
    records = [{"name": c, "code": c, "title": c} for c in ("e1", "e2", "e3")]

    written = await fixtures.apply_doctype_fixture("PtThing", records, db_session, engine)
    await db_session.commit()

    assert written == 2  # e1 exists and a seed file leaves it alone
    assert await ctx.db.get_value("PtThing", "e1", "title") == "old"
    assert await ctx.db.count("PtThing") == 3
