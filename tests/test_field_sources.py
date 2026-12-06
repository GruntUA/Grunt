"""Field owners: an integration declares, per field, whether it writes it
(``own``), fills it while empty (``fill``) or only suggests a change (``suggest``)."""

import pytest

from grunt.integrations import field_sources as fs


@pytest.fixture(autouse=True)
def clean_registry():
    saved = dict(fs._REGISTRY)
    fs._REGISTRY.clear()
    yield
    fs._REGISTRY.clear()
    fs._REGISTRY.update(saved)


def test_each_app_gets_its_own_mode():
    fs.register_field_sources("idoc", {"Employee": {"birth_date": "fill", "position": "suggest"}})
    fs.register_field_sources("cf", {"Employee": {"position": "own"}})

    assert fs.field_mode("Employee", "birth_date", "idoc") == "fill"
    assert fs.field_mode("Employee", "position", "idoc") == "suggest"
    assert fs.field_mode("Employee", "position", "cf") == "own"
    assert fs.field_mode("Employee", "birth_date", "cf") is None
    assert fs.field_mode("Asset", "serial_no", "idoc") is None


def test_field_owner_lists_own_fields_only():
    fs.register_field_sources("idoc", {"Employee": {"idoc_login": "own", "position": "suggest"}})
    assert fs.field_owner("Employee") == {"idoc_login": "idoc"}
    assert fs.field_owner("Asset") == {}


def test_reregistering_an_app_replaces_its_fields():
    fs.register_field_sources("idoc", {"Employee": {"position": "own"}})
    fs.register_field_sources("idoc", {"Employee": {"birth_date": "fill"}})
    assert fs.field_mode("Employee", "position", "idoc") is None
    assert fs.field_owner("Employee") == {}


def test_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        fs.register_field_sources("idoc", {"Employee": {"position": "write"}})


def test_two_owners_of_one_field_conflict():
    mappings = {
        "idoc": {"Employee": {"position": "own"}},
        "cf": {"Employee": {"position": "own", "salary": "own"}},
        "hr2": {"Employee": {"position": "suggest"}},
    }
    assert fs.own_conflicts(mappings) == [("Employee", "position", ["cf", "idoc"])]
    with pytest.raises(fs.FieldOwnerConflictError, match="Employee.position"):
        fs.ensure_no_owner_conflicts(mappings)


def test_owner_and_suggester_do_not_conflict():
    fs.ensure_no_owner_conflicts(
        {"idoc": {"Employee": {"position": "own"}}, "cf": {"Employee": {"position": "suggest"}}}
    )


def test_register_refuses_a_second_owner():
    fs.register_field_sources("idoc", {"Employee": {"position": "own"}})
    with pytest.raises(fs.FieldOwnerConflictError):
        fs.register_field_sources("cf", {"Employee": {"position": "own"}})
    assert fs.field_mode("Employee", "position", "cf") is None


def test_install_check_refuses_two_owners(monkeypatch):
    from grunt.startup import app_install

    monkeypatch.setattr(app_install, "doctype_conflicts", lambda *a: [])
    monkeypatch.setattr(app_install, "registry_conflicts", lambda *a: [])
    monkeypatch.setattr(
        app_install,
        "_declared_field_sources",
        lambda apps_dir, apps: {
            "idoc": {"Employee": {"position": "own"}},
            "cf": {"Employee": {"position": "own"}},
        },
    )
    with pytest.raises(fs.FieldOwnerConflictError):
        app_install._check_conflicts(["idoc", "cf"])


async def test_form_meta_marks_owned_fields_read_only(ctx):
    from grunt.api.v1.meta import get_doctype, save_doctype

    await save_doctype(
        doctype_data={
            "name": "FsCard",
            "label": "FS Card",
            "module": "core",
            "fields": [
                {"fieldname": "login", "label": "Login", "fieldtype": "Data"},
                {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
            ],
            "permissions": [{"role": "System Manager", "actions": ["read", "write"]}],
            "__is_new": True,
        }
    )
    fs.register_field_sources("idoc", {"FsCard": {"login": "own", "title": "suggest"}})

    fields = {f["fieldname"]: f for f in (await get_doctype("FsCard"))["fields"]}
    assert fields["login"]["read_only"] is True
    assert fields["login"]["owner_app"] == "idoc"
    assert "idoc" in fields["login"]["description"]
    assert not fields["title"].get("read_only")
    assert not fields["title"].get("owner_app")

    assert (await get_doctype("FsCard"))["has_field_sources"] is True
    raw = {f["fieldname"]: f for f in (await get_doctype("FsCard", raw=True))["fields"]}
    assert not raw["login"].get("read_only")


async def test_form_meta_without_sources_has_no_flag(ctx):
    from grunt.api.v1.meta import get_doctype

    assert not (await get_doctype("ToDo")).get("has_field_sources")
