"""Deleted-document snapshots without secrets (#462).

The trash now keeps no secret values: ``Password`` fields, fields flagged
``secret`` and the DocType's ``masked_fields`` - child rows too. This strips
them from the snapshots taken before. Runs before the DocType registry loads,
so a field counts as secret if the stored definition or the bundled core JSON
says so (the ``secret`` flags arrive with this release's JSON).

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-20
"""

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

_META = "grunt_metadata_doc_type"
_TRASH = "grunt_log_deleted_document"
_SECRET_TYPES = {"Password"}
_CORE = Path(__file__).resolve().parents[3]  # the grunt package


def _load(raw: Any) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


class _Secrets:
    """DocType -> (secret field names, child table field -> child DocType)."""

    def __init__(self, definitions: dict[str, dict]) -> None:
        self.cache: dict[str, tuple[set[str], dict[str, str]]] = {}
        self.definitions = definitions

    def of(self, doctype: str) -> tuple[set[str], dict[str, str]]:
        if doctype not in self.cache:
            data = self.definitions.get(doctype, {})
            drop: set[str] = set(data.get("masked_fields") or ())
            tables: dict[str, str] = {}
            for f in data.get("fields") or []:
                name = f.get("fieldname")
                if f.get("secret") or f.get("fieldtype") in _SECRET_TYPES:
                    drop.add(name)
                elif f.get("fieldtype") == "Table" and f.get("options"):
                    tables[name] = f["options"]
            self.cache[doctype] = (drop, tables)
        return self.cache[doctype]

    def strip(self, doctype: str, doc: dict) -> bool:
        drop, tables = self.of(doctype)
        changed = False
        for key in drop & doc.keys():
            del doc[key]
            changed = True
        for field, child in tables.items():
            for row in doc.get(field) or []:
                if isinstance(row, dict):
                    changed = self.strip(child, row) or changed
        return changed


def _definitions(conn: sa.Connection) -> dict[str, dict]:
    """Stored definitions, with the bundled core JSON's secret flags merged in."""
    meta = sa.table(_META, sa.column("name"), sa.column("definition", sa.JSON))
    out = {
        name: _load(raw) for name, raw in conn.execute(sa.select(meta.c.name, meta.c.definition))
    }
    for path in _CORE.glob("*/doctypes/*/*.json"):
        bundled = _load(path.read_text(encoding="utf-8"))
        name = bundled.get("name")
        if not name or "fields" not in bundled:
            continue
        stored = out.setdefault(name, {"fields": []})
        flagged = {
            f.get("fieldname")
            for f in bundled["fields"]
            if f.get("secret") or f.get("fieldtype") in _SECRET_TYPES
        }
        stored["fields"] = [
            {**f, "secret": True} if f.get("fieldname") in flagged else f
            for f in stored.get("fields") or []
        ] + [{"fieldname": n, "secret": True} for n in flagged]
        stored["masked_fields"] = sorted(
            set(stored.get("masked_fields") or ()) | set(bundled.get("masked_fields") or ())
        )
    return out


def upgrade() -> None:
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    if _TRASH not in tables or _META not in tables:
        return
    secrets = _Secrets(_definitions(conn))
    trash = sa.table(
        _TRASH, sa.column("name"), sa.column("deleted_doctype"), sa.column("data", sa.JSON)
    )
    rows = conn.execute(sa.select(trash.c.name, trash.c.deleted_doctype, trash.c.data)).all()
    for name, doctype, raw in rows:
        doc = _load(raw)
        if doc and doctype and secrets.strip(doctype, doc):
            conn.execute(sa.update(trash).where(trash.c.name == name).values(data=doc))


def downgrade() -> None:
    # The stripped values are gone for good.
    pass
