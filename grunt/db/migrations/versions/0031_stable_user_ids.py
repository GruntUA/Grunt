"""Stable user ids (#357): every user named by an email gets a random id.

Each user whose ``name`` is an address gets a new id (``autoname: hash``) and
keeps the address in ``email``; every column that holds a user - ``owner`` /
``modified_by``, Links and MultiLinks to ``User``, references to a ``User``
document, JSON values - is rewritten in this one transaction. The built-in
``system@grunt.local`` / ``guest@grunt.local`` become ``system`` / ``guest``;
addresses that name no user get an inactive user of their own. Sessions are
closed: everyone signs in again.

The work is :func:`grunt.auth.user_id_migration.migrate_user_ids` - preview it
with ``grunt users migrate-ids --dry-run``, and rerun it after an app turns a
field holding an address into a Link to ``User``. A second run finds nothing to do.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-02
"""

import logging

from alembic import op

from grunt.auth.user_id_migration import migrate_user_ids, summary

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.0031")


def upgrade() -> None:
    report = migrate_user_ids(op.get_bind())
    for line in summary(report):
        log.warning(line)


def downgrade() -> None:
    # The old names are not kept: restore the backup taken before the upgrade.
    pass
