"""``DeletedDocument`` - restorable JSON snapshots of deleted documents.

Snapshots are written by the ``after_delete`` hook in :mod:`grunt.activity.trash`.
This module holds the controller plus the whitelisted :func:`restore` /
:func:`bulk_restore` RPCs the trash-bin UI calls.
"""

import json
from datetime import UTC, datetime
from typing import Any

from grunt.api.context import whitelist
from grunt.db.api import GruntDB
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.permissions.perms import has_perm
lazy from grunt.document.api import documents

_db = GruntDB()  # stateless: reads through the context's session

# Ключі знімка, які не можна передавати в insert відновлюваного документа:
# per-user "seen" стан і аудит-поля (ядро проставляє власні).
_STRIP_ON_RESTORE = frozenset({"_seen", "owner", "created_at", "modified_at", "modified_by"})


class DeletedDocument(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    # "data" field: read it as self.data["data"] - self.data is taken by the controller.
    deleted_doctype: str | None = None  # Document type
    deleted_name: str | None = None  # Document ID
    title: str | None = None  # Name
    deleted_by: str | None = None  # Deleted by
    deleted_at: datetime | None = None  # Deleted at
    restored: bool | None = None  # Restored
    restored_at: datetime | None = None  # Restored at
    restored_to: str | None = None  # Restored as

    # end: auto-generated types


# RPC


async def _require_restore_perm() -> None:
    if not await has_perm("grunt.restore_deleted"):
        throw(_("You may not restore deleted documents"), code="FORBIDDEN")


def _snapshot_payload(snap: DeletedDocument) -> dict[str, Any]:
    # The field is called ``data`` too - ``snap.data`` is the whole record.
    raw = snap.get("data")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            throw(_("The snapshot is corrupted: invalid JSON"), code="INVALID_SNAPSHOT")
    if not isinstance(raw, dict):
        throw(_("The snapshot is empty"), code="INVALID_SNAPSHOT")
    return {k: v for k, v in raw.items() if k not in _STRIP_ON_RESTORE}


@whitelist(method="POST")
async def restore(name: str, allow_rename: bool = False) -> dict[str, Any]:
    """Відновити один видалений документ зі знімка ``name``.

    Повертає відновлений документ. Якщо оригінальний ID зайнятий - кине
    помилку, доки не передано ``allow_rename=True`` (тоді буде згенеровано
    новий ID за правилом autoname цільового DocType).

    Обмеження: зв'язки з/на інші документи, почищені каскадно при видаленні,
    назад не відновлюються; ``owner`` та час створення стають поточними.
    """
    await _require_restore_perm()

    snap = await DeletedDocument.get_doc(name)
    if snap.restored:
        throw(
            _("Already restored as “%(name)s”") % {"name": snap.restored_to or "?"},
            code="ALREADY_RESTORED",
        )

    target_dt = snap.deleted_doctype or ""  # required; empty fails the lookup below
    try:
        await doctype_registry.get(target_dt)
    except Exception:
        throw(
            _("DocType “%(doctype)s” no longer exists") % {"doctype": target_dt},
            code="DOCTYPE_GONE",
        )

    payload = _snapshot_payload(snap)
    orig_name = str(snap.deleted_name)

    if await _db.exists(target_dt, orig_name):
        if not allow_rename:
            throw(
                _("Document “%(name)s” already exists. Restore with a new ID?")
                % {"name": orig_name},
                code="NAME_TAKEN",
            )
        payload.pop("name", None)

    # The snapshot keeps no secrets: a required one (ConnectedApp.client_secret)
    # is entered again on the next save of the restored document.
    created = await documents.new_doc(
        target_dt, payload, ignore_permissions=True, ignore_required=True
    )
    await documents.set_value(
        "DeletedDocument",
        name,
        {
            "restored": True,
            "restored_at": datetime.now(UTC),
            "restored_to": created.name,
        },
        ignore_permissions=True,
    )

    log.info("trash.restored", doctype=target_dt, from_snapshot=name, restored_to=created.name)
    return created


@whitelist(method="POST")
async def bulk_restore(names: list[str], allow_rename: bool = False) -> dict[str, Any]:
    """Відновити кілька знімків. Повертає ``{restored: [...], failed: [{name, error}]}``."""
    await _require_restore_perm()

    restored: list[str] = []
    failed: list[dict[str, str]] = []
    for n in names:
        try:
            doc = await restore(n, allow_rename=allow_rename)
            restored.append(doc["name"])
        except Exception as e:  # noqa: BLE001
            failed.append({"name": n, "error": str(getattr(e, "detail", e))})
    return {"restored": restored, "failed": failed}
