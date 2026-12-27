"""``ChangeSuggestion.source`` holds at most 140 characters.

Its index ``(source, ref_doctype, ref_name, status)`` took 3460 bytes on MySQL
with ``source`` at the default VARCHAR(255) - past the 3072 InnoDB allows, so
the index was never created there. A fresh site gets 140 from the JSON; a
stored definition keeps its own ``max_length`` (the core sync leaves it to
Studio), so the field gets it here - unless the site set one itself. The
column follows at the schema sync of the same ``grunt migrate``.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-23
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

_META = "grunt_metadata_doc_type"
_DOCTYPE = "ChangeSuggestion"
_FIELD = "source"
_LENGTH = 140


def upgrade() -> None:
    conn = op.get_bind()
    if _META not in sa.inspect(conn).get_table_names():
        return
    meta = sa.table(_META, sa.column("name"), sa.column("definition", sa.JSON()))
    raw = conn.execute(sa.select(meta.c.definition).where(meta.c.name == _DOCTYPE)).scalar()
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not data:
        return
    for field in data.get("fields") or []:
        if isinstance(field, dict) and field.get("fieldname") == _FIELD:
            if field.get("max_length"):
                return  # the site's own length
            field["max_length"] = _LENGTH
            conn.execute(sa.update(meta).where(meta.c.name == _DOCTYPE).values(definition=data))
            return


def downgrade() -> None:
    pass
