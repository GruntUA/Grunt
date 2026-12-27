"""The DocType table's ``base`` - what the files gave at the last sync."""

import pytest

from grunt.metadata import store
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import doctype_registry


async def _box(db_session, engine) -> DocType:
    dt = DocType(name="BaseBox", label="Box", module="core", fields=[])
    await doctype_registry.register(dt, db_session, engine)
    return dt


@pytest.mark.asyncio
async def test_base_round_trip(ctx, db_session, engine):
    dt = await _box(db_session, engine)
    assert await store.get_base(db_session, "BaseBox") is None
    base = store.Base(dt.model_dump(mode="json"), ["label"])
    await store.set_base(db_session, "BaseBox", base)
    assert await store.get_base(db_session, "BaseBox") == base
    await store.set_base(db_session, "BaseBox", None)
    assert await store.get_base(db_session, "BaseBox") is None


@pytest.mark.asyncio
async def test_base_of_an_older_framework_gets_the_new_properties(ctx, db_session, engine):
    dt = await _box(db_session, engine)
    old = dt.model_dump(mode="json")
    del old["quick_entry"]
    await store.set_base(db_session, "BaseBox", store.Base(old, []))
    base = await store.get_base(db_session, "BaseBox")
    assert base is not None and base.definition == dt.model_dump(mode="json")


@pytest.mark.asyncio
async def test_update_doctype_keeps_base(ctx, db_session, engine):
    dt = await _box(db_session, engine)
    base = store.Base(dt.model_dump(mode="json"), [])
    await store.set_base(db_session, "BaseBox", base)
    dt.label = "Changed"
    await store.update_doctype(db_session, dt)
    assert await store.get_base(db_session, "BaseBox") == base


@pytest.mark.asyncio
async def test_base_is_not_in_the_document(ctx, db_session, engine):
    import grunt

    dt = await _box(db_session, engine)
    await store.set_base(db_session, "BaseBox", store.Base(dt.model_dump(mode="json"), []))
    doc = await grunt.get_doc("DocType", "BaseBox")
    assert "base" not in doc
