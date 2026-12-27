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


def test_owners_on_different_sites_both_register(monkeypatch):
    """One process serves several sites: two apps may own a field on different
    sites - each keeps its declaration, the owner is the one on this site."""
    fs.register_field_sources("idoc", {"Employee": {"position": "own", "birth": "fill"}})
    fs.register_field_sources("cf", {"Employee": {"position": "own"}})
    monkeypatch.setattr(fs, "_bench_apps", lambda: {"idoc", "cf"})

    monkeypatch.setattr(fs, "_site_apps", lambda: {"grunt", "idoc"})
    assert fs.field_owner("Employee") == {"position": "idoc"}
    assert fs.field_mode("Employee", "birth", "idoc") == "fill"
    assert fs.field_mode("Employee", "position", "cf") is None

    monkeypatch.setattr(fs, "_site_apps", lambda: {"grunt", "cf"})
    assert fs.field_owner("Employee") == {"position": "cf"}
    assert not fs.has_sources("Asset")


def test_app_missing_on_this_site_declares_nothing_here(monkeypatch):
    fs.register_field_sources("idoc", {"Employee": {"position": "suggest"}})
    monkeypatch.setattr(fs, "_bench_apps", lambda: {"idoc"})
    monkeypatch.setattr(fs, "_site_apps", lambda: {"grunt"})
    assert not fs.has_sources("Employee")
    assert fs.field_mode("Employee", "position", "idoc") is None


def test_hooks_modules_of_one_app_add_up():
    fs.register_field_sources("idoc", {"Employee": {"login": "own"}}, part="idoc.hr.hooks")
    fs.register_field_sources("idoc", {"Employee": {"position": "suggest"}}, part="idoc.x.hooks")
    assert fs.field_mode("Employee", "login", "idoc") == "own"
    assert fs.field_mode("Employee", "position", "idoc") == "suggest"

    # A reload of one module replaces only that module's declaration.
    fs.register_field_sources("idoc", {}, part="idoc.x.hooks")
    assert fs.field_mode("Employee", "position", "idoc") is None
    assert fs.field_mode("Employee", "login", "idoc") == "own"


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
        app_install._check_conflicts(["idoc", "cf"], {})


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
    await ctx.new_doc("GruntInstalledApp", {"name": "idoc", "title": "айДок"})

    fields = {f["fieldname"]: f for f in (await get_doctype("FsCard"))["fields"]}
    assert fields["login"]["read_only"] is True
    assert fields["login"]["owner_app"] == "idoc"
    assert "айДок" in fields["login"]["description"]
    assert not fields["title"].get("read_only")
    assert not fields["title"].get("owner_app")

    assert (await get_doctype("FsCard"))["has_field_sources"] is True
    raw = {f["fieldname"]: f for f in (await get_doctype("FsCard", raw=True))["fields"]}
    assert not raw["login"].get("read_only")


async def test_form_meta_without_sources_has_no_flag(ctx):
    from grunt.api.v1.meta import get_doctype

    assert not (await get_doctype("ToDo")).get("has_field_sources")


def test_install_registers_field_sources_before_after_install(tmp_path, monkeypatch):
    """``grunt app install`` runs no server lifespan: the app's after_install may
    already sync, so its field_sources are registered with its record hooks."""
    from grunt.apps.loader import register_record_hooks

    app_dir = tmp_path / "fsapp"
    pkg = app_dir / "fsapp"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "hooks.py").write_text('field_sources = {"Employee": {"login": "own"}}\n')
    monkeypatch.syspath_prepend(str(app_dir))

    register_record_hooks(app_dir)

    assert fs.field_mode("Employee", "login", "fsapp") == "own"


def test_site_without_a_config_sees_every_app(monkeypatch):
    """A site that lists no installed apps (a test site) filters nothing out."""
    from grunt.site.manager import current_site, site_manager

    fs.register_field_sources("idoc", {"Employee": {"position": "suggest"}})
    monkeypatch.setattr(fs, "_bench_apps", lambda: {"idoc"})
    monkeypatch.setattr(site_manager, "get_site_config", lambda site: {})
    fs._site_apps_cache.clear()
    token = current_site.set("no-config.example")
    try:
        assert fs.field_mode("Employee", "position", "idoc") == "suggest"
    finally:
        current_site.reset(token)
        fs._site_apps_cache.clear()


def test_doctype_without_fields_is_still_declared():
    """``{"Department": {}}`` - the app only leaves notes on its documents."""
    fs.register_field_sources("idoc", {"Department": {}})
    assert fs.has_sources("Department")
