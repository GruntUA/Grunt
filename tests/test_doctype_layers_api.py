"""The site's DocType changes over HTTP methods and in the CLI."""

import json
from contextlib import asynccontextmanager

import click
import pytest
from click.testing import CliRunner
from fastapi import HTTPException

from grunt.api.v1 import doctype_layers as api
from grunt.cli import doctype as cli
from grunt.metadata import local_changes, scaffold, store
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import doctype_registry
from grunt.testkit import write_app_manifest
from tests.support import make_user


def _f(name: str, **attrs) -> dict:
    return {"fieldname": name, "label": name.title(), "fieldtype": "Data", **attrs}


@pytest.fixture
async def box(tmp_path, monkeypatch, ctx, db_session, engine):
    """ApiBox of the app ``apiapp``: a relabelled ``title``, an added ``phone``."""
    from grunt.site.manager import site_manager

    monkeypatch.setattr(site_manager, "bench_dir", tmp_path)
    app = tmp_path / "apps" / "apiapp"
    write_app_manifest(app, {"name": "apiapp"})
    (app / "apiapp").mkdir(parents=True, exist_ok=True)
    data = {"name": "ApiBox", "label": "Box", "module": "apiapp", "app": "apiapp"}
    shipped = DocType.model_validate({**data, "fields": [_f("title")]})
    await doctype_registry.register(shipped, db_session, engine)
    await store.set_base(db_session, "ApiBox", store.Base(shipped.model_dump(mode="json"), []))
    path = scaffold.export_doctype_files(shipped, app_name="apiapp")
    assert path
    edited = DocType.model_validate({**data, "fields": [_f("title", label="Topic"), _f("phone")]})
    await doctype_registry.update(edited, db_session, engine)
    await db_session.commit()

    @asynccontextmanager
    async def session(site):
        yield db_session, engine

    monkeypatch.setattr(cli, "_site_session", session)

    def fields() -> list[tuple[str, str]]:
        with open(path) as file:
            return [(f["fieldname"], f["label"]) for f in json.load(file)["fields"]]

    return fields


@pytest.mark.asyncio
async def test_methods_need_the_right_to_manage_doctypes(box, db_session, engine):
    import grunt

    async with grunt.context(db_session, engine, make_user("plain@example.com", roles=[])):
        for method in (api.get_changes, api.write_to_app, api.discard):
            with pytest.raises(HTTPException) as e:
                await method("ApiBox")
            assert e.value.status_code == 403


@pytest.mark.asyncio
async def test_get_changes(box):
    got = await api.get_changes("ApiBox")
    assert (got["app"], got["is_new"], got["conflicts"]) == ("apiapp", False, [])
    changes = {c["path"]: c for c in got["changes"]}
    title = changes["fields.title.label"]
    assert (title["kind"], title["before"], title["after"]) == ("changed", "Title", "Topic")
    assert title["conflict"] is False
    assert changes["fields.phone"]["after"] == "Phone"


@pytest.mark.asyncio
async def test_write_and_discard(box):
    with pytest.raises(HTTPException) as e:
        await api.write_to_app("ApiBox", ["nope"])
    assert e.value.status_code == 422
    await api.write_to_app("ApiBox", ["fields.phone"])
    assert box() == [("title", "Title"), ("phone", "Phone")]
    left = await api.discard("ApiBox")
    assert left["changes"] == []


def test_values_are_shown_short():
    assert api.shown(None) == api.shown([]) == ""
    assert api.shown(False) == "false"
    assert api.shown(["a", "b"]) == '["a", "b"]'
    assert api.shown("a\n  b") == "a b"
    assert len(api.shown("x" * 200)) == 80


@pytest.mark.asyncio
async def test_cli_diff(box, capsys):
    await cli._diff("ApiBox", None)
    out = capsys.readouterr().out
    assert "~ fields.title.label: Title -> Topic" in out
    assert "+ fields.phone" in out
    with pytest.raises(click.ClickException):
        await cli._diff("NoSuchBox", None)


@pytest.mark.asyncio
async def test_cli_export_to_app(box, db_session):
    await cli._write_to_app("ApiBox", ("fields.phone",), None)
    assert box() == [("title", "Title"), ("phone", "Phone")]
    await cli._write_to_app("ApiBox", (), None)
    assert box() == [("title", "Topic"), ("phone", "Phone")]
    assert (await local_changes.local_changes(db_session, "ApiBox")).changes == []


@pytest.mark.asyncio
async def test_cli_discard_asks(box, db_session, monkeypatch):
    def refuse(*args, **kwargs):
        raise click.Abort

    monkeypatch.setattr(click, "confirm", refuse)
    with pytest.raises(click.Abort):
        await cli._discard("ApiBox", False, None)
    assert (await local_changes.local_changes(db_session, "ApiBox")).changes
    await cli._discard("ApiBox", True, None)
    assert (await local_changes.local_changes(db_session, "ApiBox")).changes == []


def test_cli_export_options():
    result = CliRunner().invoke(cli.doctype_export, ["ApiBox", "--only", "fields.phone"])
    assert result.exit_code == 2 and "--to-app" in result.output
