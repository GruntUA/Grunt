"""One account per address, whatever its case (#357, stage 5).

``User.email`` is now stored trimmed and in lower case
(:func:`grunt.auth.addresses.normalize_email`) and looked up the same way, so
the unique index on the column holds case-insensitively. This brings the
stored addresses to that form. Two accounts whose addresses differ only in
case are left as they are and named in the log - an administrator decides
which one keeps the address.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-02
"""

import logging
from collections import defaultdict

import sqlalchemy as sa
from alembic import op

from grunt.auth.addresses import normalize_email
from grunt.metadata.compiler import get_table_name

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.0032")


def upgrade() -> None:
    conn = op.get_bind()
    table = get_table_name("auth", "User")
    if not sa.inspect(conn).has_table(table):
        return
    users = sa.table(table, sa.column("name"), sa.column("email"))
    groups: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for name, email in conn.execute(sa.select(users.c.name, users.c.email)).tuples():
        if email:
            groups[normalize_email(email)].append((name, email))
    for normal, rows in groups.items():
        if len(rows) > 1:
            log.warning(
                "users %s share the address %s (in different case) - left as is",
                ", ".join(sorted(name for name, _ in rows)),
                normal,
            )
            continue
        name, email = rows[0]
        if email != normal:
            conn.execute(sa.update(users).where(users.c.name == name).values(email=normal))


def downgrade() -> None:
    # The original case of an address is not kept; it does not matter for mail.
    pass
