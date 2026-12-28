"""What the site changed in a DocType survives ``grunt migrate``; the rest follows
the files (grunt.metadata.local_changes)."""

import json

import pytest

from grunt.metadata import store
from grunt.metadata.doctype import DocType
from grunt.metadata.field import DocField
from grunt.metadata.layers import diff
from grunt.metadata.registry import doctype_registry
from grunt.testkit import write_app_manifest


def _f(name: str, **attrs) -> dict:
    return {"fieldname": name, "label": name, "fieldtype": "Data", **attrs}


@pytest.fixture
def release(tmp_path, monkeypatch, engine):
    """An installed app with one DocType; call it to ship its JSON."""
    from grunt.site.manager import site_manager

    sites_dir = tmp_path / "sites"
    (sites_dir / "testsite").mkdir(parents=True)
    monkeypatch.setattr(site_manager, "bench_dir", tmp_path)
    monkeypatch.setattr(site_manager, "sites_dir", sites_dir)
    monkeypatch.setattr(site_manager, "get_engine", lambda site_name: engine)
    app = tmp_path / "apps" / "layerapp"
    write_app_manifest(app, {"name": "layerapp"})
    dt_dir = app / "layerapp" / "doctypes" / "LocalBox"
    dt_dir.mkdir(parents=True)
    (sites_dir / "testsite" / "grunt.site").write_text(json.dumps({"installed_apps": ["layerapp"]}))

    def ship(*fields: dict, **attrs):
        path = dt_dir / "LocalBox.json"
        data = {"name": "LocalBox", "label": "Box", "module": "layerapp", "fields": list(fields)}
        path.write_text(json.dumps({**data, **attrs}))
        return path

    return ship


async def _migrate(session) -> set[str]:
    from grunt.startup import app_install

    synced = await app_install.register_installed_app_doctypes(session, "testsite")
    await session.commit()
    return synced


async def _stored(session, name: str = "LocalBox") -> DocType:
    return DocType.model_validate(await store.get_definition(session, name))


async def _edit(session, engine, change, name: str = "LocalBox") -> None:
    """Save the DocType as Studio does."""
    dt = await _stored(session, name)
    change(dt)
    await doctype_registry.update(DocType.model_validate(dt.model_dump()), session, engine)
    await session.commit()


def _local_edit(dt: DocType) -> None:
    dt.fields[0].label = "Site label"
    dt.fields.append(DocField.model_validate(_f("phone")))


@pytest.mark.asyncio
async def test_local_changes_survive_migrate(ctx, db_session, engine, release):
    release(_f("title"))
    await _migrate(db_session)
    await _edit(db_session, engine, _local_edit)

    release(_f("title", required=True), _f("email"))
    assert await _migrate(db_session) == {"LocalBox"}
    dt = await _stored(db_session)
    assert {f.fieldname for f in dt.fields} == {"title", "phone", "email"}
    assert (dt.fields[0].label, dt.fields[0].required) == ("Site label", True)
    base = await store.get_base(db_session, "LocalBox")
    assert base is not None and base.conflicts == []
    assert {c.path for c in diff(base.definition, dt.model_dump(mode="json"))} == {
        "fields.title.label",
        "fields.phone",
    }


@pytest.mark.asyncio
async def test_conflict_is_reported_until_resolved(ctx, db_session, engine, release):
    release(_f("title"))
    await _migrate(db_session)
    await _edit(db_session, engine, _local_edit)
    release(_f("title", label="App label"))
    for _ in range(2):  # still there after the next migrate
        await _migrate(db_session)
        base = await store.get_base(db_session, "LocalBox")
        assert base is not None and base.conflicts == ["fields.title.label"]
    assert (await _stored(db_session)).fields[0].label == "Site label"

    def accept(dt: DocType) -> None:
        dt.fields[0].label = "App label"

    await _edit(db_session, engine, accept)
    await _migrate(db_session)
    base = await store.get_base(db_session, "LocalBox")
    assert base is not None and base.conflicts == []


@pytest.mark.asyncio
async def test_second_migrate_writes_nothing(ctx, db_session, engine, release, monkeypatch):
    release(_f("title"))
    await _migrate(db_session)
    await _edit(db_session, engine, _local_edit)
    await _migrate(db_session)

    async def refuse(*args):
        raise AssertionError("written again")

    monkeypatch.setattr(store, "set_base", refuse)
    assert await _migrate(db_session) == set()


@pytest.mark.asyncio
async def test_first_migrate_of_an_app_doctype_takes_the_file(ctx, db_session, engine, release):
    release(_f("title"))
    await _migrate(db_session)
    await _edit(db_session, engine, _local_edit)
    await store.set_base(db_session, "LocalBox", None)  # synced before bases existed

    release(_f("title"), _f("email"))
    await _migrate(db_session)
    assert [f.fieldname for f in (await _stored(db_session)).fields] == ["title", "email"]
    assert await store.get_base(db_session, "LocalBox") is not None


def _core(*fields: dict, **attrs) -> DocType:
    data = {"name": "CoreBox", "label": "Core", "module": "core", "app": "grunt"}
    return DocType.model_validate({**data, "fields": list(fields), **attrs})


async def _inject(session, source: DocType) -> DocType:
    await doctype_registry._inject_core(source, session, sync_db=True)
    await session.commit()
    return await _stored(session, "CoreBox")


@pytest.mark.asyncio
async def test_first_migrate_of_a_core_doctype_keeps_studio_fields(ctx, db_session, engine):
    await _inject(db_session, _core(_f("title")))
    await _edit(db_session, engine, _local_edit, "CoreBox")
    await store.set_base(db_session, "CoreBox", None)

    dt = await _inject(db_session, _core(_f("title"), _f("email")))
    assert {f.fieldname for f in dt.fields} == {"title", "phone", "email"}
    assert dt.fields[0].label == "title"  # as before bases: the file's label
    base = await store.get_base(db_session, "CoreBox")
    assert base is not None
    assert [c.path for c in diff(base.definition, dt.model_dump(mode="json"))] == ["fields.phone"]


@pytest.mark.asyncio
async def test_core_changes_survive(ctx, db_session, engine):
    await _inject(db_session, _core(_f("title"), _f("old")))

    def edit(dt: DocType) -> None:
        _local_edit(dt)
        dt.fields = [f for f in dt.fields if f.fieldname != "old"]

    await _edit(db_session, engine, edit, "CoreBox")
    source = _core(_f("title", required=True), _f("old"))
    await _inject(db_session, source.model_copy(deep=True))
    dt = await _inject(db_session, source)
    assert [f.fieldname for f in dt.fields] == ["title", "phone"]
    assert (dt.fields[0].label, dt.fields[0].required) == ("Site label", True)

    # a start without migrate merges in memory and writes nothing
    await doctype_registry._inject_core(_core(_f("title"), _f("new")), db_session)
    assert "new" in {f.fieldname for f in doctype_registry._doctypes["CoreBox"].fields}
    assert "new" not in {f.fieldname for f in (await _stored(db_session, "CoreBox")).fields}


@pytest.mark.asyncio
async def test_uninstall_leaves_no_local_removal(ctx, db_session, engine):
    from grunt.cli.app import _extension_fields, _strip_extension_fields
    from grunt.metadata.extensions import DoctypeExtension, apply_extensions

    ext = DoctypeExtension("addon", "CoreBox", (_f("ref"),), {"title": {"required": True}})
    dt = await _inject(db_session, apply_extensions(_core(_f("title")), [ext]))
    assert [f.fieldname for f in dt.fields] == ["title", "ref"]

    found = _extension_fields("addon", [dt], skip=set())
    await _strip_extension_fields(db_session, engine, found, "addon")
    dt = await _stored(db_session, "CoreBox")
    base = await store.get_base(db_session, "CoreBox")
    assert [f.fieldname for f in dt.fields] == ["title"] and not dt.fields[0].required
    assert base is not None and diff(base.definition, dt.model_dump(mode="json")) == []


@pytest.mark.asyncio
async def test_doctype_sync_keeps_local_changes(ctx, db_session, engine, release, monkeypatch):
    from grunt.cli import doctype as cli

    release(_f("title"))
    await _migrate(db_session)
    await _edit(db_session, engine, _local_edit)
    path = release(_f("title"), _f("email"))
    monkeypatch.setattr(cli, "_find_doctype_json", lambda name: (path, "layerapp"))
    assert await cli._sync_one("LocalBox", db_session, engine)
    dt = await _stored(db_session)
    assert {f.fieldname for f in dt.fields} == {"title", "phone", "email"}
    assert dt.fields[0].label == "Site label"


@pytest.mark.asyncio
@pytest.mark.parametrize("core", [True, False])
async def test_release_clashing_with_a_local_change_still_arrives(
    ctx, db_session, engine, release, core
):
    """The clashing change gives way and is reported; the others stay."""

    def edit(dt: DocType) -> None:
        dt.fields[0].index = True
        dt.fields[0].label = "Site label"
        dt.public_attachments = True

    fields = (_f("title", fieldtype="Section"), _f("email"))
    if core:
        await _inject(db_session, _core(_f("title")))
        await _edit(db_session, engine, edit, "CoreBox")
        await _inject(db_session, _core(*fields, force_private_attachments=True))
    else:
        release(_f("title"))
        await _migrate(db_session)
        await _edit(db_session, engine, edit)
        release(*fields, force_private_attachments=True)
        await _migrate(db_session)
    name = "CoreBox" if core else "LocalBox"
    dt = await _stored(db_session, name)
    assert [f.fieldname for f in dt.fields] == ["title", "email"]
    assert (dt.fields[0].label, dt.fields[0].index) == ("Site label", False)
    assert dt.force_private_attachments and not dt.public_attachments
    base = await store.get_base(db_session, name)
    assert base is not None
    assert base.conflicts == ["fields.title.index", "public_attachments"]


@pytest.mark.asyncio
async def test_first_sync_of_a_core_doctype_does_not_invent_changes(ctx, db_session, engine):
    """Properties the old sync never brought from the JSON follow it now; what
    differs otherwise is kept, its origin unknown."""
    await _inject(db_session, _core(_f("title"), _f("dropped"), autoname="hash"))
    await store.set_base(db_session, "CoreBox", None)
    release = _core(
        _f("title", no_copy=True, mandatory_depends_on="eval:1"),
        sort_field="title",
        autoname="field:title",
    )
    dt = await _inject(db_session, release.model_copy(deep=True))
    for again in (False, True):  # the mark stays after the next migrate
        if again:
            dt = await _inject(db_session, release.model_copy(deep=True))
        base = await store.get_base(db_session, "CoreBox")
        assert base is not None
        paths = {c.path for c in diff(base.definition, dt.model_dump(mode="json"))}
        assert paths == {"autoname", "fields.dropped"}
        assert set(base.unsure) == paths and base.conflicts == []
    assert (dt.sort_field, dt.autoname) == ("title", "hash")
    assert dt.fields[0].no_copy and dt.fields[0].mandatory_depends_on == "eval:1"


@pytest.mark.asyncio
async def test_uninstall_after_the_site_removed_the_field(ctx, db_session, engine):
    from grunt.cli.app import _extension_fields, _strip_extension_fields
    from grunt.metadata.extensions import DoctypeExtension, apply_extensions

    ext = DoctypeExtension("addon", "CoreBox", (_f("ref"),))
    await _inject(db_session, apply_extensions(_core(_f("title")), [ext]))

    def remove(dt: DocType) -> None:
        dt.fields = [f for f in dt.fields if f.fieldname != "ref"]

    await _edit(db_session, engine, remove, "CoreBox")
    dt = await _stored(db_session, "CoreBox")
    found = _extension_fields("addon", [dt], skip=set())
    await _strip_extension_fields(db_session, engine, found, "addon")
    base = await store.get_base(db_session, "CoreBox")
    assert base is not None and diff(base.definition, dt.model_dump(mode="json")) == []
