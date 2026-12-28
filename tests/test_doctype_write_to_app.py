"""Saving a DocType changes the site only; writing its files is a separate step
(grunt.metadata.local_changes)."""

import ast
import json

import pytest

from grunt.errors import APIError
from grunt.metadata import local_changes as lc
from grunt.metadata import source_sync, store
from grunt.metadata.doctype import DocType
from grunt.testkit import write_app_manifest

READ = {"role": "All", "actions": ["read"]}
SITE = {"role": "System Manager", "actions": ["read", "write"]}


def _f(name: str, **attrs) -> dict:
    return {"fieldname": name, "label": name, "fieldtype": "Data", **attrs}


@pytest.fixture
async def box(tmp_path, monkeypatch, ctx, db_session, engine):
    """The migrated DocType WriteBox of the app ``writeapp``; ``addon`` is installed too."""
    from grunt.site.manager import site_manager

    sites_dir = tmp_path / "sites"
    (sites_dir / "testsite").mkdir(parents=True)
    monkeypatch.setattr(site_manager, "bench_dir", tmp_path)
    monkeypatch.setattr(site_manager, "sites_dir", sites_dir)
    monkeypatch.setattr(site_manager, "get_engine", lambda site_name: engine)
    for app in ("writeapp", "addon"):
        write_app_manifest(tmp_path / "apps" / app, {"name": app})
        (tmp_path / "apps" / app / app).mkdir(parents=True, exist_ok=True)
    (sites_dir / "testsite" / "grunt.site").write_text(
        json.dumps({"installed_apps": ["writeapp", "addon"]})
    )

    class Box:
        apps = tmp_path / "apps"
        file = apps / "writeapp" / "writeapp" / "doctypes" / "WriteBox" / "WriteBox.json"

        def ship(self, *fields: dict, **attrs) -> None:
            data = {"name": "WriteBox", "label": "Box", "module": "writeapp"}
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps({**data, "fields": list(fields), **attrs}))

        async def migrate(self) -> set[str]:
            from grunt.startup import app_install

            synced = await app_install.register_installed_app_doctypes(db_session, "testsite")
            await db_session.commit()
            return synced

        async def save(self, **values) -> None:
            await ctx.save_doc("DocType", "WriteBox", values)
            await db_session.commit()

        async def paths(self, name: str = "WriteBox") -> list[str]:
            return [c.path for c in (await lc.local_changes(db_session, name)).changes]

        def shipped(self) -> dict:
            return json.loads(self.file.read_text())

        async def stored(self) -> DocType:
            return DocType.model_validate(await store.get_definition(db_session, "WriteBox"))

    for module in (lc, source_sync):
        monkeypatch.setattr(module, "site_cache_key", lambda: "testsite")
    made = Box()
    made.ship(_f("title"), permissions=[READ])
    await made.migrate()
    return made


EDITED = [_f("title", label="Topic"), _f("phone")]


@pytest.mark.asyncio
@pytest.mark.parametrize("debug", [True, False])
async def test_save_writes_no_file(box, monkeypatch, debug):
    from grunt.config import settings

    monkeypatch.setattr(settings, "debug", debug)
    before = box.file.read_text()
    await box.save(fields=EDITED, permissions=[SITE])
    assert box.file.read_text() == before
    assert set(await box.paths()) == {"permissions", "fields.title.label", "fields.phone"}


@pytest.mark.asyncio
async def test_new_doctype_is_written_whole(box, ctx, db_session):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(
        doctype_data={
            "name": "FreshBox",
            "label": "Fresh",
            "module": "writeapp",
            "app": "writeapp",
            "fields": [_f("title", label="Title")],
        }
    )
    folder = box.file.parent.parent / "FreshBox"
    assert not folder.exists()
    assert (await lc.local_changes(db_session, "FreshBox")).is_new

    path = await lc.write_to_app(db_session, "FreshBox")
    assert path == str(folder / "FreshBox.json")
    ast.parse((folder / "FreshBox.py").read_text())
    got = await lc.local_changes(db_session, "FreshBox")
    assert not got.is_new and got.changes == []


@pytest.mark.asyncio
async def test_write_selected_changes(box, db_session):
    await box.save(fields=EDITED, permissions=[SITE])
    await lc.write_to_app(db_session, "WriteBox", ["fields.phone"])
    shipped = box.shipped()
    assert [(f["fieldname"], f["label"]) for f in shipped["fields"]] == [
        ("title", "title"),
        ("phone", "phone"),
    ]
    assert shipped["permissions"] == [READ]
    assert set(await box.paths()) == {"permissions", "fields.title.label"}
    # and they are still the site's after a migrate
    await box.migrate()
    assert (await box.stored()).fields[0].label == "Topic"
    assert set(await box.paths()) == {"permissions", "fields.title.label"}


@pytest.mark.asyncio
async def test_write_all_leaves_no_changes(box, db_session):
    await box.save(fields=EDITED, permissions=[SITE])
    await lc.write_to_app(db_session, "WriteBox")
    await db_session.commit()
    assert box.shipped()["permissions"] == [SITE]
    assert "permissions_base" not in box.shipped()
    assert await box.paths() == []
    assert await box.migrate() == set()


@pytest.mark.asyncio
async def test_written_conflict_is_settled(box, db_session):
    await box.save(fields=[_f("title", label="Topic")])
    box.ship(_f("title", label="App"), permissions=[READ])
    await box.migrate()
    assert (await lc.local_changes(db_session, "WriteBox")).conflicts == ["fields.title.label"]
    await lc.write_to_app(db_session, "WriteBox")
    assert (await lc.local_changes(db_session, "WriteBox")).conflicts == []
    assert box.shipped()["fields"][0]["label"] == "Topic"


@pytest.mark.asyncio
async def test_write_refused_when_file_is_newer(box, db_session):
    await box.save(fields=EDITED)
    box.ship(_f("title"), _f("email"), permissions=[READ])  # git pull, no migrate
    before = box.file.read_text()
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 409
    assert box.file.read_text() == before


@pytest.mark.asyncio
async def test_write_refused_for_dependent_choice(box, db_session):
    await box.save(fields=EDITED, indexes=[["title", "phone"]])
    before = box.file.read_text()
    with pytest.raises(Exception) as e:
        await lc.write_to_app(db_session, "WriteBox", ["indexes"])
    assert getattr(e.value, "status_code", None) == 422
    assert box.file.read_text() == before
    assert "indexes" in await box.paths()


@pytest.mark.asyncio
async def test_unknown_change_is_refused(box, db_session):
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox", ["fields.nope"])
    assert e.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "module"), [("../evil", "writeapp"), ("A B", "writeapp"), ("Evil", "../../evil")]
)
async def test_unsafe_name_is_refused(box, db_session, name, module):
    dt = DocType(name=name, label="x", module=module, app="writeapp", fields=[])
    await store.insert_doctype(db_session, dt)
    before = sorted(box.apps.parent.rglob("*"))
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, name)
    assert e.value.status_code == 422
    assert sorted(box.apps.parent.rglob("*")) == before


@pytest.mark.asyncio
async def test_unwritable_folder_keeps_the_base(box, db_session, monkeypatch):
    from grunt.metadata import scaffold

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied", "/apps/writeapp")

    await box.save(fields=EDITED)
    monkeypatch.setattr(scaffold, "export_doctype_files", refuse)
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 422 and "/apps/writeapp" in str(e.value.detail)
    assert "fields.phone" in await box.paths()


@pytest.mark.asyncio
async def test_extension_field_goes_to_its_app(box, db_session):
    await box.save(fields=[_f("title"), _f("ref", source_app="addon")])
    await lc.write_to_app(db_session, "WriteBox")
    await db_session.commit()
    ext = json.loads((box.apps / "addon/addon/doctype_ext/WriteBox.json").read_text())
    assert [f["fieldname"] for f in ext["fields"]] == ["ref"]
    assert [f["fieldname"] for f in box.shipped()["fields"]] == ["title"]
    assert await box.paths() == []
    assert await box.migrate() == set()


@pytest.mark.asyncio
async def test_discard_restores_the_base(box, db_session, engine):
    from sqlalchemy import inspect

    await box.save(fields=EDITED, permissions=[SITE], title_field="title")
    await lc.discard(db_session, "WriteBox")
    await db_session.commit()
    dt = await box.stored()
    assert [(f.fieldname, f.label) for f in dt.fields] == [("title", "title")]
    assert [(p.role, p.actions) for p in dt.permissions] == [("All", ["read"])]
    assert dt.title_field == "name"
    assert await box.paths() == []
    async with engine.connect() as conn:
        columns = await conn.run_sync(
            lambda c: [x["name"] for x in inspect(c).get_columns("grunt_writeapp_write_box")]
        )
    assert "phone" in columns  # the data stays


@pytest.mark.asyncio
async def test_discard_needs_the_files(box, ctx, db_session):
    dt = DocType(name="SiteBox", label="x", module="core", fields=[])
    await store.insert_doctype(db_session, dt)
    with pytest.raises(APIError) as e:
        await lc.discard(db_session, "SiteBox")
    assert e.value.status_code == 422


@pytest.mark.asyncio
async def test_before_the_first_migrate_the_file_is_the_base(box, db_session):
    await box.save(fields=EDITED)
    await store.set_base(db_session, "WriteBox", None)
    got = await lc.local_changes(db_session, "WriteBox")
    assert not got.is_new
    assert {c.path for c in got.changes} == {"fields.title.label", "fields.phone"}


def test_label_line_break_stays_in_the_comment():
    from grunt.utils.codegen import _render_type_block

    fields = [
        _f("a", label="x\n    import os"),
        _f("rows", fieldtype="Table", label="r", options="T\r    import sys"),
    ]
    tree = ast.parse("class C:\n" + _render_type_block(fields))
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Import)]


@pytest.mark.asyncio
@pytest.mark.parametrize("app", ["grunt", "unknown", "absent"])
async def test_field_of_an_app_not_on_the_site_is_refused(box, db_session, app):
    """Written, it would be in no file this site reads - and lost here."""
    write_app_manifest(box.apps / "absent", {"name": "absent"})  # in the bench, not installed
    await box.save(fields=[_f("title"), _f("ref", source_app=app)])
    before = box.file.read_text()
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 422 and app in str(e.value.detail)
    assert box.file.read_text() == before
    assert "ref" in {f.fieldname for f in (await box.stored()).fields}


@pytest.mark.asyncio
async def test_extension_app_name_is_not_a_path(box, db_session):
    write_app_manifest(box.apps.parent / "outside", {"name": "outside"})
    title = _f("title", required=True, ext_base={"../outside": {"required": False}})
    await box.save(fields=[title])
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 422
    assert not list((box.apps.parent / "outside").rglob("WriteBox.json"))


@pytest.mark.asyncio
async def test_write_without_a_base_never_overwrites_a_pulled_file(box, db_session):
    await box.save(fields=EDITED)
    await store.set_base(db_session, "WriteBox", None)
    box.ship(_f("title"), _f("newer"))
    before = box.file.read_text()
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 409
    assert box.file.read_text() == before


@pytest.mark.asyncio
async def test_failed_write_puts_every_file_back(box, db_session, monkeypatch):
    from grunt.metadata import scaffold

    def refuse(path, *args):
        raise PermissionError(13, "Permission denied", str(path))

    await box.save(fields=[_f("title", label="Topic"), _f("ref", source_app="addon")])
    before = {p: p.read_bytes() for p in box.apps.rglob("*") if p.is_file()}
    monkeypatch.setattr(scaffold, "render_template", refuse)  # the controller, after the JSON
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 422
    assert {p: p.read_bytes() for p in box.apps.rglob("*") if p.is_file()} == before
    monkeypatch.undo()


@pytest.mark.asyncio
async def test_choice_naming_a_field_left_out_is_refused(box, db_session):
    await box.save(fields=EDITED, sort_field="phone", search_fields=["title", "phone"])
    before = box.file.read_text()
    for path in ("sort_field", "search_fields"):
        with pytest.raises(APIError) as e:
            await lc.write_to_app(db_session, "WriteBox", [path])
        assert e.value.status_code == 422 and "phone" in str(e.value.detail)
    assert box.file.read_text() == before


@pytest.mark.asyncio
async def test_python_keywords(box, db_session, engine):
    dt = DocType(name="None", label="x", module="writeapp", app="writeapp", fields=[])
    await store.insert_doctype(db_session, dt)
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "None")
    assert e.value.status_code == 422

    # A NUL would break the generated Python. PostgreSQL cannot store one.
    label = "nul" if engine.dialect.name == "postgresql" else "nul\x00l"
    await box.save(fields=[_f("title", label=label), _f("class"), _f("import")])
    await lc.write_to_app(db_session, "WriteBox")
    ast.parse((box.file.parent / "WriteBox.py").read_text())
    assert {f["fieldname"] for f in box.shipped()["fields"]} == {"title", "class", "import"}


@pytest.mark.asyncio
async def test_changes_of_unknown_origin_are_written_only_by_name(box, db_session):
    await box.save(fields=EDITED)
    base = await store.get_base(db_session, "WriteBox")
    assert base is not None
    unsure = store.Base(base.definition, [], ["fields.title.label"])
    await store.set_base(db_session, "WriteBox", unsure)
    got = await lc.local_changes(db_session, "WriteBox")
    assert got.unsure == ["fields.title.label"] and got.by_default == ["fields.phone"]
    await lc.write_to_app(db_session, "WriteBox")
    assert [f["label"] for f in box.shipped()["fields"]] == ["title", "phone"]
    with pytest.raises(APIError) as e:  # nothing else left: say so, write nothing
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 422
    await lc.write_to_app(db_session, "WriteBox", ["fields.title.label"])
    assert box.shipped()["fields"][0]["label"] == "Topic"
    assert await box.paths() == []


@pytest.mark.asyncio
async def test_changed_module_does_not_block_other_changes(box, db_session):
    await box.save(fields=EDITED, module="other")
    await lc.write_to_app(db_session, "WriteBox")
    assert box.shipped()["module"] == "writeapp"
    assert len(box.shipped()["fields"]) == 2
    assert await box.paths() == ["module"]
    with pytest.raises(APIError) as e:  # its folder is code: moved by hand
        await lc.write_to_app(db_session, "WriteBox", ["module"])
    assert e.value.status_code == 422


@pytest.mark.asyncio
async def test_choice_for_a_new_doctype_is_refused(box, db_session):
    dt = DocType(name="FreshBox", label="x", module="writeapp", app="writeapp", fields=[])
    await store.insert_doctype(db_session, dt)
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "FreshBox", ["fields.phone"])
    assert e.value.status_code == 422
    assert not (box.file.parent.parent / "FreshBox").exists()


@pytest.mark.asyncio
async def test_unreadable_file_is_named(box, db_session):
    await box.save(fields=EDITED)
    box.file.write_text("<<<<<<< HEAD\n{}\n")
    with pytest.raises(APIError) as e:
        await lc.write_to_app(db_session, "WriteBox")
    assert e.value.status_code == 409 and "WriteBox.json" in str(e.value.detail)


@pytest.mark.asyncio
async def test_new_doctype_without_an_app_gets_its_owner(box, db_session):
    dt = DocType(name="FreshBox", label="x", module="writeapp", fields=[])
    await store.insert_doctype(db_session, dt)
    await lc.write_to_app(db_session, "FreshBox")
    stored = await store.get_definition(db_session, "FreshBox")
    assert stored is not None and stored["app"] == "writeapp"


@pytest.mark.asyncio
async def test_discard_with_an_app_role_missing_on_the_site(box, db_session):
    box.ship(_f("title"), permissions=[{"role": "Nobody Here", "actions": ["read"]}])
    await box.migrate()
    await box.save(permissions=[SITE])
    await lc.discard(db_session, "WriteBox")
    assert [p.role for p in (await box.stored()).permissions] == ["Nobody Here"]
    with pytest.raises(Exception, match="Typo Role"):
        await box.save(permissions=[{"role": "Typo Role", "actions": ["read"]}])


@pytest.mark.asyncio
async def test_extension_field_placed_first_stays_first(box, db_session):
    await box.save(fields=[_f("ref", source_app="addon"), _f("title")])
    await lc.write_to_app(db_session, "WriteBox")
    await db_session.commit()
    assert await box.paths() == []
    assert await box.migrate() == set()
    assert [f.fieldname for f in (await box.stored()).fields] == ["ref", "title"]


@pytest.mark.asyncio
async def test_marker_in_a_label(box, db_session):
    fields = [_f("title", label="x # end: auto-generated types"), _f("phone")]
    await box.save(fields=fields)
    await lc.write_to_app(db_session, "WriteBox")
    await box.save(fields=[*fields, _f("email")])
    await lc.write_to_app(db_session, "WriteBox")
    source = (box.file.parent / "WriteBox.py").read_text()
    assert source.count("phone:") == 1 and source.count("email:") == 1
