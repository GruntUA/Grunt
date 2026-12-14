"""DocType names are global: a name defined twice refuses the install (#365)."""

import json

import pytest

from grunt.apps import conflicts
from grunt.apps.conflicts import DoctypeConflict, DoctypeConflictError
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import doctype_registry
from grunt.testkit import write_app_manifest


def _app(apps, name, doctypes=(), module=None, **tool):
    write_app_manifest(apps / name, **tool)
    for dt in doctypes:
        dt_dir = apps / name / (module or name) / "doctypes" / dt
        dt_dir.mkdir(parents=True)
        (dt_dir / f"{dt}.json").write_text(json.dumps({"name": dt, "module": module or name}))


def test_two_apps_with_one_name(tmp_path):
    _app(tmp_path, "cms", ["CmsPage", "Post"])
    _app(tmp_path, "blog", ["Post"])
    _app(tmp_path, "shop", ["Post"])  # not installed together - ignored

    found = conflicts.doctype_conflicts(tmp_path, ["grunt", "cms", "blog"])

    assert found == [DoctypeConflict("Post", ("cms", "blog"))]


def test_app_reusing_a_core_name(tmp_path):
    _app(tmp_path, "cms", ["User"])

    assert conflicts.doctype_conflicts(tmp_path, ["cms"]) == [
        DoctypeConflict("User", ("grunt", "cms"))
    ]


def test_one_app_defining_a_name_in_two_modules(tmp_path):
    _app(tmp_path, "cms", ["Post"], modules=["cms", "news"])
    _app(tmp_path, "cms", ["Post"], module="news", modules=["cms", "news"])

    assert conflicts.doctype_conflicts(tmp_path, ["cms"]) == [
        DoctypeConflict("Post", ("cms", "cms"))
    ]


def test_a_module_listed_twice_is_not_a_conflict(tmp_path):
    _app(tmp_path, "cms", ["Post"], modules=["cms", "cms"])

    assert conflicts.doctype_conflicts(tmp_path, ["cms"]) == []


def test_a_broken_doctype_file_is_left_to_the_install(tmp_path):
    """``[]`` / ``null`` / no name - the install logs and skips such a file;
    the check must not stop on it."""
    _app(tmp_path, "cms", ["Post"])
    for dt, text in (("Empty", "[]"), ("Null", "null"), ("NoName", "{}"), ("Bad", "{")):
        dt_dir = tmp_path / "cms" / "cms" / "doctypes" / dt
        dt_dir.mkdir(parents=True)
        (dt_dir / f"{dt}.json").write_text(text)

    assert set(conflicts.app_doctype_names(tmp_path / "cms")) == {"Post"}


def test_a_dir_without_an_app_manifest_is_skipped(tmp_path):
    """The install registers nothing from it - neither does the check count it."""
    _app(tmp_path, "cms", ["Post"])
    stale = tmp_path / "oldblog" / "oldblog" / "doctypes" / "Post"
    stale.mkdir(parents=True)
    (stale / "Post.json").write_text(json.dumps({"name": "Post"}))

    assert conflicts.doctype_conflicts(tmp_path, ["cms", "oldblog"]) == []


def test_adopted_doctype_is_not_a_conflict(tmp_path):
    _app(tmp_path, "hrm", ["Employee"])
    _app(tmp_path, "staff", ["Employee"], depends_on=["hrm"], adopts=["Employee"])

    assert conflicts.doctype_conflicts(tmp_path, ["hrm", "staff"]) == []


def test_adopts_without_depending_on_the_owner_is_a_conflict(tmp_path):
    _app(tmp_path, "hrm", ["Employee"])
    _app(tmp_path, "staff", ["Employee"], adopts=["Employee"])

    assert conflicts.doctype_conflicts(tmp_path, ["hrm", "staff"]) == [
        DoctypeConflict("Employee", ("hrm", "staff"))
    ]


def test_error_names_every_owner(tmp_path):
    _app(tmp_path, "cms", ["Post"])
    _app(tmp_path, "blog", ["Post"])

    with pytest.raises(DoctypeConflictError, match=r"Post: cms, blog\nRename"):
        conflicts.ensure_no_conflicts(conflicts.doctype_conflicts(tmp_path, ["cms", "blog"]))


def _stored(monkeypatch, name, app, module):
    dt = DocType(name=name, label=name, module=module, app=app, fields=[])
    monkeypatch.setitem(doctype_registry._doctypes, name, dt)


def test_site_doctype_with_the_name(tmp_path, monkeypatch):
    _app(tmp_path, "cms", ["CmsSiteMade"])
    _stored(monkeypatch, "CmsSiteMade", None, "custom")

    assert conflicts.registry_conflicts(tmp_path, ["cms"]) == [
        DoctypeConflict("CmsSiteMade", ("site", "cms"))
    ]


def test_desk_doctype_exported_to_the_app(tmp_path, monkeypatch):
    # Made in the desk in the app's module, then written to the app's files.
    _app(tmp_path, "cms", ["CmsDeskMade"])
    _stored(monkeypatch, "CmsDeskMade", None, "cms")

    assert conflicts.registry_conflicts(tmp_path, ["cms"]) == []


def test_stored_doctype_of_a_removed_app(tmp_path, monkeypatch):
    _app(tmp_path, "cms", ["CmsLeftover"])
    _stored(monkeypatch, "CmsLeftover", "oldcms", "oldcms")

    assert conflicts.registry_conflicts(tmp_path, ["cms"]) == [
        DoctypeConflict("CmsLeftover", ("oldcms", "cms"))
    ]


def test_stored_doctype_the_app_took_over(tmp_path, monkeypatch):
    _app(tmp_path, "hrm")
    _app(tmp_path, "staff", ["StaffMoved"], depends_on=["hrm"], adopts=["StaffMoved"])
    _stored(monkeypatch, "StaffMoved", "hrm", "hrm")

    assert conflicts.registry_conflicts(tmp_path, ["staff"]) == []
