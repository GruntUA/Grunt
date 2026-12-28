"""Secrets leave neither with the answer to a save nor through the version history."""

import importlib
import json

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from grunt.api.v1.document.history import restore_version
from grunt.document.versioning import version_service
from grunt.hooks import DOC_EVENT_REGISTRY, on_doc
from grunt.integrations.oauth import MASK

ROW = {
    "name": "SecretRow",
    "label": "Secret row",
    "module": "core",
    "is_child": True,
    "fields": [
        {"fieldname": "host", "label": "Host", "fieldtype": "Data"},
        {"fieldname": "token", "label": "Token", "fieldtype": "Password"},
    ],
}
KEEPER = {
    "name": "SecretKeeper",
    "label": "Secret keeper",
    "module": "core",
    "masked_fields": ["pin"],
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {"fieldname": "pin", "label": "Pin", "fieldtype": "Data"},
        {"fieldname": "phrase", "label": "Phrase", "fieldtype": "Password"},
        {"fieldname": "rows", "label": "Rows", "fieldtype": "Table", "options": "SecretRow"},
    ],
    "permissions": [{"role": "System Manager", "actions": ["read", "write", "create", "delete"]}],
}


@pytest.fixture
async def app(ctx):
    return await ctx.new_doc(
        "ConnectedApp",
        {"title": "T", "provider": "Google", "client_id": "i", "client_secret": "s3cr3t"},
    )


@pytest.fixture
async def keeper(ctx):
    from grunt.api.v1.meta import save_doctype

    for data in (ROW, KEEPER):
        await save_doctype(doctype_data={**data, "__is_new": True})
    doc = await ctx.new_doc(
        "SecretKeeper",
        {"title": "a", "pin": "p1n", "phrase": "ph1", "rows": [{"host": "h1", "token": "t0k1"}]},
    )
    await ctx.db._session().commit()
    return doc


async def _versions(ctx, name):
    return await version_service.get_versions(ctx.db._session(), "SecretKeeper", name)


# The answer to a save


async def test_a_new_document_comes_back_masked(ctx, app):
    assert app["client_secret"] == MASK
    assert await ctx.db.get_value("ConnectedApp", app["name"], "client_secret") == "s3cr3t"


async def test_a_saved_document_comes_back_masked(ctx, app):
    saved = await ctx.save_doc("ConnectedApp", app["name"], {"client_secret": MASK, "tenant": "x"})
    assert saved["client_secret"] == MASK
    saved = await ctx.save_doc("ConnectedApp", app["name"], {"client_secret": "n3w"})
    assert saved["client_secret"] == MASK
    assert await ctx.db.get_value("ConnectedApp", app["name"], "client_secret") == "n3w"


async def test_masking_the_answer_leaves_other_listeners_the_document(ctx, keeper, monkeypatch):
    """Webhooks get the saved data after the commit: a mask must not change it."""
    from grunt.document import pipeline

    seen = []
    original = pipeline.after_write

    async def after_write(event, session, doctype, doc, *args, **kwargs):
        seen.append(doc)
        return await original(event, session, doctype, doc, *args, **kwargs)

    async def mask(doc, method=None, **kwargs):
        assert method == "save_doc"
        doc["phrase"] = MASK
        doc["rows"][0]["token"] = MASK

    monkeypatch.setattr(pipeline, "after_write", after_write)
    on_doc("SecretKeeper", "after_read")(mask)
    try:
        saved = await ctx.save_doc("SecretKeeper", keeper["name"], {"title": "b"})
    finally:
        DOC_EVENT_REGISTRY.pop("SecretKeeper", None)
    assert (saved["phrase"], saved["rows"][0]["token"]) == (MASK, MASK)
    assert seen
    assert (seen[-1]["phrase"], seen[-1]["rows"][0]["token"]) == ("ph1", "t0k1")


# The history


async def test_history_keeps_no_secret(ctx, keeper):
    rows = [{**keeper["rows"][0], "host": "h2", "token": "t0k2"}]
    await ctx.save_doc(
        "SecretKeeper", keeper["name"], {"title": "b", "pin": "n", "phrase": "ph2", "rows": rows}
    )
    [version] = await _versions(ctx, keeper["name"])
    assert [c["field"] for c in version["changes"]] == ["rows", "title"]
    text = json.dumps(version["changes"])
    assert not [s for s in ("p1n", "ph1", "ph2", "t0k1", "t0k2") if s in text]
    assert "h1" in text and "h2" in text


async def test_a_changed_secret_alone_is_only_an_activity(ctx, keeper):
    """Who changed it and when stays known; the values do not."""
    await ctx.save_doc("SecretKeeper", keeper["name"], {"phrase": "ph2"})
    assert await _versions(ctx, keeper["name"]) == []
    [entry] = await ctx.db.get_all(
        "ActivityLog",
        filters={"ref_doctype": "SecretKeeper", "doc_id": keeper["name"], "action": "Update"},
        fields=["*"],
    )
    assert "phrase" in str(entry)
    assert "ph2" not in str(entry)


async def test_restoring_a_version_keeps_the_secret(ctx, keeper):
    await ctx.save_doc("SecretKeeper", keeper["name"], {"title": "b"})
    await ctx.save_doc("SecretKeeper", keeper["name"], {"title": "c", "phrase": "ph2"})
    versions = await _versions(ctx, keeper["name"])
    await restore_version("SecretKeeper", keeper["name"], versions[-1]["id"])
    [stored] = await ctx.db.get_all("SecretKeeper", fields=["title", "phrase", "pin"])
    assert (stored["title"], stored["phrase"], stored["pin"]) == ("b", "ph2", "p1n")
    [row] = await ctx.db.get_all("SecretRow", fields=["host", "token"])
    assert (row["host"], row["token"]) == ("h1", "t0k1")


# Migration 0035: the history written before


def test_old_versions_lose_secrets(tmp_path):
    migration = importlib.import_module("grunt.db.migrations.versions.0035_history_without_secrets")
    definitions = {d["name"]: {**d} for d in (ROW, KEEPER)}
    change = lambda f, old, new: {"field": f, "old": old, "new": new}  # noqa: E731
    versions = {
        "mixed": ("SecretKeeper", [change("title", "a", "b"), change("phrase", "x", "y")]),
        "only": ("SecretKeeper", [change("pin", "1", "2")]),
        "rows": (
            "SecretKeeper",
            [change("rows", [{"host": "h", "token": "t"}], [{"host": "g", "token": "t"}])],
        ),
        "rows-only": (
            "SecretKeeper",
            [change("rows", [{"host": "h", "token": "t"}], [{"host": "h", "token": "u"}])],
        ),
        "core": ("User", [change("hashed_password", "h1", "h2"), change("email", "a", "b")]),
        "plain": ("Unknown", [change("phrase", "x", "y")]),
    }
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'site.db'}")
    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE grunt_metadata_doc_type (name VARCHAR, definition JSON)",
            "CREATE TABLE grunt_doc_version (name VARCHAR PRIMARY KEY, ref_doctype VARCHAR, "
            "changes JSON)",
        ):
            conn.execute(sa.text(ddl))
        for name, d in definitions.items():
            conn.execute(
                sa.text("INSERT INTO grunt_metadata_doc_type VALUES (:n, :d)"),
                {"n": name, "d": json.dumps(d)},
            )
        for name, (doctype, changes) in versions.items():
            conn.execute(
                sa.text("INSERT INTO grunt_doc_version VALUES (:n, :dt, :c)"),
                {"n": name, "dt": doctype, "c": json.dumps(changes)},
            )
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()  # nothing left to strip
        rows = conn.execute(sa.text("SELECT name, changes FROM grunt_doc_version"))
        after = {name: json.loads(changes) for name, changes in rows}

    assert after == {
        "mixed": [change("title", "a", "b")],
        "rows": [change("rows", [{"host": "h"}], [{"host": "g"}])],
        "core": [change("email", "a", "b")],
        "plain": [change("phrase", "x", "y")],
    }
