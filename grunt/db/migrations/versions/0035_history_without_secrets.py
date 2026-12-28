"""Version history without secrets.

A version kept the old and new value of every changed field, secrets included,
and whoever may read a document may read its history. New versions leave out
``Password`` fields, fields flagged ``secret`` and the DocType's
``masked_fields`` - child rows too. This strips them from the versions written
before; a version with nothing else in it goes. That a secret was changed, by
whom and when, stays in the activity log. What counts as a secret is found as
in 0033.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-28
"""

import importlib
import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

_META = "grunt_metadata_doc_type"
_VERSIONS = "grunt_doc_version"
_trash = importlib.import_module("grunt.db.migrations.versions.0033_trash_without_secrets")


def _strip(secrets: Any, doctype: str, changes: list[dict]) -> list[dict]:
    drop, tables = secrets.of(doctype)
    kept = []
    for change in changes:
        field = change.get("field")
        if field in drop:
            continue
        if field in tables:
            for rows in (change.get("old"), change.get("new")):
                for row in rows or []:
                    if isinstance(row, dict):
                        secrets.strip(tables[field], row)
            if change.get("old") == change.get("new"):
                continue
        kept.append(change)
    return kept


def upgrade() -> None:
    conn = op.get_bind()
    existing = set(sa.inspect(conn).get_table_names())
    if _VERSIONS not in existing or _META not in existing:
        return
    definitions = _trash._definitions(conn)
    secrets = _trash._Secrets(definitions)
    versions = sa.table(
        _VERSIONS, sa.column("name"), sa.column("ref_doctype"), sa.column("changes", sa.JSON)
    )
    for doctype in definitions:
        drop, tables = secrets.of(doctype)
        if not drop and not any(secrets.of(child)[0] for child in tables.values()):
            continue
        rows = conn.execute(
            sa.select(versions.c.name, versions.c.changes).where(versions.c.ref_doctype == doctype)
        ).all()
        for name, raw in rows:
            before = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(before, list):
                continue
            original = json.dumps(before)
            after = _strip(secrets, doctype, before)
            here = versions.c.name == name
            if not after and before:
                conn.execute(sa.delete(versions).where(here))
            elif json.dumps(after) != original:
                conn.execute(sa.update(versions).where(here).values(changes=after))


def downgrade() -> None:
    # The stripped values are gone for good.
    pass
