"""Migration 0033: old trash snapshots lose their secrets (#462)."""

import importlib
import json
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration = importlib.import_module("grunt.db.migrations.versions.0033_trash_without_secrets")


def _snapshots(conn) -> dict[str, dict]:
    rows = conn.execute(sa.text("SELECT name, data FROM grunt_log_deleted_document"))
    return {name: json.loads(data) for name, data in rows}


def test_old_snapshots_lose_secrets(tmp_path: Path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'site.db'}")
    definitions = {
        # Stored before this release: no `secret` flags yet - the bundled JSON has them.
        "User": {"fields": [{"fieldname": "email"}, {"fieldname": "hashed_password"}]},
        "Vault": {
            "masked_fields": ["pin"],
            "fields": [
                {"fieldname": "title", "fieldtype": "Data"},
                {"fieldname": "pin", "fieldtype": "Data"},
                {"fieldname": "pass", "fieldtype": "Password"},
                {"fieldname": "rows", "fieldtype": "Table", "options": "VaultRow"},
            ],
        },
        "VaultRow": {"fields": [{"fieldname": "token", "fieldtype": "Password"}]},
    }
    snapshots = {
        "s1": ("User", {"email": "a@x.ua", "hashed_password": "h", "mfa_secret": "m"}),
        "s2": ("Vault", {"title": "V", "pin": "1", "pass": "p", "rows": [{"token": "t", "x": 1}]}),
        "s3": ("Unknown", {"title": "kept"}),
    }
    with engine.begin() as conn:
        conn.execute(
            sa.text("CREATE TABLE grunt_metadata_doc_type (name VARCHAR, definition JSON)")
        )
        for name, d in definitions.items():
            conn.execute(
                sa.text("INSERT INTO grunt_metadata_doc_type VALUES (:n, :d)"),
                {"n": name, "d": json.dumps(d)},
            )
        conn.execute(
            sa.text(
                "CREATE TABLE grunt_log_deleted_document "
                "(name VARCHAR PRIMARY KEY, deleted_doctype VARCHAR, data JSON)"
            )
        )
        for name, (doctype, data) in snapshots.items():
            conn.execute(
                sa.text("INSERT INTO grunt_log_deleted_document VALUES (:n, :dt, :d)"),
                {"n": name, "dt": doctype, "d": json.dumps(data)},
            )
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()  # nothing left to strip

        after = _snapshots(conn)

    assert after["s1"] == {"email": "a@x.ua"}
    assert after["s2"] == {"title": "V", "rows": [{"x": 1}]}
    assert after["s3"] == {"title": "kept"}
