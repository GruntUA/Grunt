"""DocTypes on one table (``table_name``) define the columns they share the same
way - otherwise each sync would alter the column back and forth (#524)."""

import json

import pytest
from click.testing import CliRunner
from fastapi import HTTPException

from grunt.apps.conflicts import SharedColumnError
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import doctype_registry
from grunt.metadata.shared_tables import shared_column_conflicts
from grunt.testkit import write_app_manifest

TABLE = "grunt_test_shared_box"


def _f(name: str = "code", **attrs) -> dict:
    return {"fieldname": name, "label": name, "fieldtype": "Data", **attrs}


def _data(name: str, *fields: dict, **attrs) -> dict:
    return {
        "name": name,
        "label": name,
        "module": "test",
        "table_name": TABLE,
        "fields": list(fields),
        **attrs,
    }


def _dt(name: str, *fields: dict, **attrs) -> DocType:
    return DocType.model_validate(_data(name, *fields, **attrs))


def _found(*doctypes: DocType) -> list[tuple[str, str, str]]:
    return [(c.column, c.doctype, c.other) for c in shared_column_conflicts(doctypes)]


def test_a_different_length_is_a_conflict():
    a, b = _dt("SharedA", _f(max_length=140)), _dt("SharedB", _f(max_length=255))
    assert _found(a, b) == [("code", "SharedA", "SharedB")]


def test_a_different_type_is_a_conflict():
    a, b = _dt("SharedA", _f()), _dt("SharedB", _f(fieldtype="Int"))
    assert _found(a, b) == [("code", "SharedA", "SharedB")]


def test_field_types_stored_alike_are_not_a_conflict():
    a = _dt("SharedA", _f(), _f("only_a"))
    b = _dt("SharedB", _f(fieldtype="Link", options="User"), _f("only_b", fieldtype="Int"))
    assert _found(a, b) == []


def test_other_tables_and_virtual_doctypes_are_not_compared():
    a = _dt("SharedA", _f())
    other = _dt("SharedB", _f(fieldtype="Int"), table_name="grunt_test_other")
    virtual = _dt("SharedC", _f(fieldtype="Int"), storage="virtual")
    assert _found(a, other, virtual) == []


def test_a_table_named_by_default_counts():
    a = _dt("SharedBox", _f(), table_name=None)  # grunt_test_shared_box
    assert _found(a, _dt("SharedB", _f(fieldtype="Int"))) == [("code", "SharedB", "SharedBox")]


@pytest.mark.asyncio
async def test_creating_a_conflicting_doctype_is_refused(ctx, db_session, engine):
    await doctype_registry.register(_dt("SharedA", _f(max_length=140)), db_session, engine)

    with pytest.raises(HTTPException) as e:
        await doctype_registry.register(_dt("SharedB", _f(max_length=255)), db_session, engine)

    assert e.value.status_code == 422
    assert "SharedA" in e.value.detail
    assert "code" in e.value.detail
    assert await doctype_registry.get_or_none("SharedB") is None


@pytest.mark.asyncio
async def test_saving_a_conflicting_change_is_refused(ctx, db_session, engine):
    await doctype_registry.register(_dt("SharedA", _f()), db_session, engine)
    await doctype_registry.register(_dt("SharedB", _f()), db_session, engine)

    with pytest.raises(HTTPException) as e:
        await doctype_registry.update(_dt("SharedB", _f(fieldtype="Int")), db_session, engine)

    assert e.value.status_code == 422
    assert (await doctype_registry.get("SharedB")).fields[0].fieldtype == "Data"


@pytest.mark.asyncio
async def test_a_doctype_not_loaded_yet_is_compared(ctx, db_session, engine):
    await doctype_registry.register(_dt("SharedA", _f()), db_session, engine)
    await db_session.commit()
    doctype_registry.forget("SharedA")

    with pytest.raises(HTTPException, match="SharedA"):
        await doctype_registry.register(_dt("SharedB", _f(fieldtype="Int")), db_session, engine)


@pytest.fixture
def ship(tmp_path, monkeypatch, engine):
    """An installed app; call it with its DocTypes' JSON to release them."""
    from grunt.site.manager import site_manager

    site = tmp_path / "sites" / "testsite"
    site.mkdir(parents=True)
    (site / "grunt.site").write_text(json.dumps({"installed_apps": ["sharedapp"]}))
    monkeypatch.setattr(site_manager, "bench_dir", tmp_path)
    monkeypatch.setattr(site_manager, "sites_dir", tmp_path / "sites")
    monkeypatch.setattr(site_manager, "get_engine", lambda site_name: engine)
    app = tmp_path / "apps" / "sharedapp"
    write_app_manifest(app, {"name": "sharedapp"})

    def release(*doctypes: dict) -> None:
        for data in doctypes:
            path = app / "sharedapp" / "doctypes" / data["name"] / f"{data['name']}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({**data, "module": "sharedapp"}))

    return release


async def _register(session) -> set[str]:
    from grunt.startup.app_install import register_installed_app_doctypes

    return await register_installed_app_doctypes(session, "testsite")


@pytest.mark.asyncio
async def test_an_app_shipping_a_conflict_is_refused_before_any_write(ctx, db_session, ship):
    ship(_data("SharedA", _f()), _data("SharedB", _f(fieldtype="Int")))

    with pytest.raises(SharedColumnError, match="code.*SharedA.*SharedB"):
        await _register(db_session)

    assert await doctype_registry.get_or_none("SharedA") is None


@pytest.mark.asyncio
async def test_an_app_may_widen_the_column_in_both_at_once(ctx, db_session, ship):
    ship(_data("SharedA", _f(max_length=140)), _data("SharedB", _f(max_length=140)))
    await _register(db_session)

    wider = [_data(n, _f(max_length=255)) for n in ("SharedA", "SharedB", "SharedC")]
    ship(*wider)

    assert await _register(db_session) == {"SharedA", "SharedB", "SharedC"}


@pytest.mark.asyncio
async def test_a_new_app_doctype_conflicting_with_one_made_on_the_site_is_refused(
    ctx, db_session, engine, ship
):
    await doctype_registry.register(_dt("SiteMade", _f(max_length=140)), db_session, engine)
    ship(_data("SharedA", _f(max_length=255)))

    with pytest.raises(SharedColumnError, match="SharedA.*SiteMade"):
        await _register(db_session)

    assert await doctype_registry.get_or_none("SharedA") is None


@pytest.mark.asyncio
async def test_a_new_app_doctype_is_compared_on_a_table_the_app_uses_already(
    ctx, db_session, engine, ship
):
    ship(_data("SharedA", _f("title")))
    await _register(db_session)
    await doctype_registry.register(_dt("SiteMade", _f(max_length=255)), db_session, engine)
    ship(_data("SharedB", _f(max_length=140)))

    with pytest.raises(SharedColumnError, match="SharedB.*SiteMade"):
        await _register(db_session)

    assert await doctype_registry.get_or_none("SharedB") is None


@pytest.mark.asyncio
async def test_a_new_app_doctype_may_come_with_a_column_the_app_widens(
    ctx, db_session, engine, ship
):
    """The site's DocType can't follow before the app's stored one is widened."""
    ship(_data("SharedA", _f(max_length=140)))
    await _register(db_session)
    await doctype_registry.register(_dt("SiteMade", _f(max_length=140)), db_session, engine)
    ship(_data("SharedA", _f(max_length=255)), _data("SharedB", _f(max_length=255)))

    assert await _register(db_session) == {"SharedA", "SharedB"}


@pytest.mark.asyncio
async def test_an_update_conflicting_with_one_made_on_the_site_is_stored(
    ctx, db_session, engine, ship
):
    """Refusing it would leave no way out: the site's DocType can't be saved with
    the new length while the app's old one is stored."""
    ship(_data("SharedA", _f(max_length=140)))
    await _register(db_session)
    await doctype_registry.register(_dt("SiteMade", _f(max_length=140)), db_session, engine)

    ship(_data("SharedA", _f(max_length=255)))
    assert await _register(db_session) == {"SharedA"}

    await doctype_registry.update(_dt("SiteMade", _f(max_length=255)), db_session, engine)


@pytest.mark.asyncio
async def test_doctype_sync_refuses_a_conflict(ctx, db_session, engine, ship, capsys):
    from grunt.cli.doctype import _sync_one

    await doctype_registry.register(_dt("SiteMade", _f()), db_session, engine)
    ship(_data("SharedA", _f(fieldtype="Int")))

    assert not await _sync_one("SharedA", db_session, engine)

    assert "SiteMade" in capsys.readouterr().err
    assert await doctype_registry.get_or_none("SharedA") is None


@pytest.mark.asyncio
async def test_doctype_sync_takes_a_column_widened_in_both_files(ctx, db_session, engine, ship):
    from grunt.cli.doctype import _sync_one

    ship(_data("SharedA", _f(max_length=140)), _data("SharedB", _f(max_length=140)))
    await _register(db_session)
    ship(_data("SharedA", _f(max_length=255)), _data("SharedB", _f(max_length=255)))

    assert await _sync_one("SharedA", db_session, engine)
    assert await _sync_one("SharedB", db_session, engine)


@pytest.mark.asyncio
async def test_uninstall_takes_back_a_column_widened_in_both(ctx, db_session, engine):
    """The DocTypes are restored one by one: they differ until the last one is."""
    from grunt.cli.app import _extension_fields, _strip_extension_fields

    widened = _f(max_length=255, ext_base={"addon": {"max_length": 140}})
    for name in ("SharedA", "SharedB"):
        await doctype_registry.register(_dt(name, widened), db_session, engine)

    found = _extension_fields("addon", await doctype_registry.list_all(), skip=set())
    await _strip_extension_fields(db_session, engine, found, "addon")

    for name in ("SharedA", "SharedB"):
        assert (await doctype_registry.get(name)).fields[0].max_length == 140


def test_migrate_reports_a_stored_conflict_and_leaves_the_column(tmp_path, monkeypatch):
    """A conflict stored before the check: the same error on every run, and the
    column keeps its type. The rest of the migration still runs - the search
    index does not read a column the skipped sync has not added."""
    import sqlite3

    from grunt.cli.db import db_migrate
    from grunt.db import write_intent
    from grunt.site.manager import site_manager

    site = tmp_path / "sites" / "shared"
    site.mkdir(parents=True)
    (site / ".env").write_text("DATABASE_URL=sqlite+aiosqlite:///./grunt.db\n")
    (site / "grunt.site").write_text(json.dumps({"installed_apps": ["grunt"]}))
    monkeypatch.setattr(site_manager, "sites_dir", tmp_path / "sites")
    monkeypatch.setattr(site_manager, "engines", {})
    monkeypatch.setattr(site_manager, "session_makers", {})
    monkeypatch.setattr(write_intent, "_process_default", write_intent._process_default)

    def migrate():
        return CliRunner().invoke(db_migrate, ["--site", "shared"])

    first = migrate()
    assert first.exit_code == 0, first.output

    with sqlite3.connect(site / "grunt.db") as conn:
        conn.execute(f"CREATE TABLE {TABLE} (name VARCHAR(255) PRIMARY KEY, code INTEGER)")
        hides = [{"role": "Guest", "actions": ["read"], "hidden_fields": ["added"]}]
        a = _dt("SharedA", _f(), _f("added"), in_global_search=True, permissions=hides)
        for dt in (a, _dt("SharedB", _f(fieldtype="Int"))):
            conn.execute(
                "INSERT INTO grunt_metadata_doc_type (name, owner, label, module, definition)"
                " VALUES (?, 'system', ?, 'test', ?)",
                (dt.name, dt.name, dt.model_dump_json()),
            )

    for _run in range(2):
        result = migrate()
        assert result.exit_code != 0
        assert "SharedA" in result.output
        assert "SharedB" in result.output
        assert "Fixtures applied." in result.output
        with sqlite3.connect(site / "grunt.db") as conn:
            columns = {r[1]: r[2] for r in conn.execute(f"PRAGMA table_info({TABLE})")}
        assert columns["code"] == "INTEGER"
