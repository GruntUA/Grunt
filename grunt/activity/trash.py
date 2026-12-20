"""Soft-delete snapshots - Ґрунтів кошик видалених документів.

Коли документ видаляється, ядро (:mod:`~grunt.document.mixins.lifecycle`)
робить повний ``load_document`` знімок (скаляри + дочірні таблиці + MultiLink) і
проганяє його через ``fire("after_delete", doc=existing, ...)``. Тут ми ловимо
цей знімок і кладемо його у DocType ``DeletedDocument`` у переносній формі
(:mod:`grunt.document.portable`: без системних полів і секретів), звідки
документ можна відновити методом :func:`restore`.

Реєстрація хука - у :mod:`grunt.main` (wildcard ``after_delete``), поряд із
``grunt.activity.log_activity``.
"""

from datetime import UTC, datetime
from typing import Any

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.metadata.registry import doctype_registry
lazy from grunt.document.api import documents
lazy from grunt.document.portable import to_portable


def _title_of(dt: Any, doc: dict[str, Any]) -> str:
    """Best-effort human-readable label for the snapshot.

    Prefers the DocType's ``title_field``; when that is unset (``"name"``) falls
    back to a conventionally-named field so the trash list isn't a wall of ids.
    """
    tf = getattr(dt, "title_field", None) or "name"
    val = doc.get(tf) if tf != "name" else None
    if not val:
        for cand in ("title", "subject", "label", "full_name", "name"):
            if doc.get(cand):
                val = doc[cand]
                break
    return str(val or doc.get("name") or "")[:255]


async def snapshot_deleted_document(event: str, **kwargs: Any) -> None:
    """``after_delete`` wildcard hook: stash a restorable JSON snapshot.

    Best-effort - a failure here is logged and never blocks the delete
    (``_call_hook`` already swallows exceptions, but we guard anyway so a
    partial snapshot is never written).
    """
    doctype = kwargs.get("doctype")
    doc = kwargs.get("doc")
    if not doctype or not isinstance(doc, dict):
        return
    if not doc.get("name"):
        return

    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        return

    # Дочірні рядки їдуть у знімку батька; окремих табличних доктайпів,
    # віртуальних та інших журналів не чіпаємо.
    if getattr(dt, "is_child", False) or not getattr(dt, "has_table", True):
        return
    if getattr(dt, "is_log", False):
        return
    # Точкове вимкнення для конкретного DocType (за замовчуванням увімкнено).
    if getattr(dt, "track_deletions", True) is False:
        return

    user_obj = kwargs.get("user")
    deleted_by = getattr(user_obj, "name", None) or str(user_obj or SYSTEM_USER_ID)

    session = require_session()
    try:
        async with system_context(session):
            await documents.new_doc(
                "DeletedDocument",
                {
                    "deleted_doctype": doctype,
                    "deleted_name": str(doc["name"]),
                    "title": _title_of(dt, doc),
                    "deleted_by": deleted_by,
                    "deleted_at": datetime.now(UTC),
                    "data": await to_portable(dt, doc),
                },
            )
    except Exception as e:  # noqa: BLE001
        log.warning("trash.snapshot_failed", error=str(e), doctype=doctype, doc_id=doc.get("name"))
