"""A document as portable JSON - and back.

One form for every place a document leaves the database to be written again
later: fixture export, standard records, ``grunt fixtures dump`` / ``load``
and the trash.

:func:`to_portable` keeps the schema only: ``name`` (top level), physical
fields, MultiLink lists and child rows (each naming its ``doctype``). Never
system columns (``owner``, timestamps, ``_seen``…), virtual or layout fields,
secrets (:attr:`~grunt.metadata.field.DocField.is_secret`) or the DocType's
``masked_fields``. ``None`` values are dropped.

:func:`from_portable` writes such a dict through the normal document
pipeline (``new_doc`` / ``save_doc`` coerce ISO strings and fill defaults),
choosing between insert and update by whether the document exists.
"""

import json
from typing import Any, Literal

from grunt.document.serde import to_json, with_doctype
from grunt.metadata.registry import doctype_registry
from grunt.utils.attr_dict import AttrDict
lazy from grunt.document.api import documents
lazy from grunt.document.meta import Meta

Mode = Literal["insert", "update", "upsert"]


async def to_portable(meta: Meta, data: dict[str, Any], *, child: bool = False) -> dict[str, Any]:
    """*data* (a loaded document) in portable form, fields in schema order."""
    out: dict[str, Any] = {}
    if not child and data.get("name") is not None:
        out["name"] = data["name"]

    table_fieldnames = meta.get_table_fieldnames()
    multilink_fieldnames = {f.fieldname for f in meta.get_multilink_fields()}
    masked = set(getattr(meta.doc, "masked_fields", None) or ())

    for f in meta.doc.fields:
        value = data.get(f.fieldname)
        if value is None or f.fieldname == "name" or f.fieldname in masked or f.is_secret:
            continue
        if f.fieldname in table_fieldnames:
            child_meta = await doctype_registry.get_meta(f.options or "")
            if child_meta is None or not value:
                continue
            out[f.fieldname] = [
                with_doctype(child_meta.doc.name, await to_portable(child_meta, row, child=True))
                for row in value
                if isinstance(row, dict)
            ]
        elif f.fieldname in multilink_fieldnames:
            if value:
                out[f.fieldname] = list(value)
        elif f.is_physical:
            out[f.fieldname] = value

    return json_compatible(out)


def json_compatible(value: Any) -> Any:
    """Round-trip through JSON so dates/decimals compare equal to a JSON file."""
    return json.loads(to_json(value))


def schema_values(meta: Meta, data: dict[str, Any]) -> dict[str, Any]:
    """*data* without the keys that are not the DocType's fields - system
    columns, ``doctype``, ``_seen``… - keeping ``name``."""
    return {k: v for k, v in data.items() if k == "name" or meta.has_field(k)}


async def from_portable(
    doctype: str,
    data: dict[str, Any],
    *,
    mode: Mode = "insert",
    exists: bool | None = None,
    **kwargs: Any,
) -> tuple[Literal["inserted", "updated"], AttrDict]:
    """Write *data* as a document of *doctype*: insert it, update the existing
    document of the same ``name``, or either (``upsert``) - by whether it
    exists (*exists*, if the caller already knows). A failed write raises its
    own error; an upsert never retries the other way. *kwargs* go to
    ``new_doc`` / ``save_doc`` (e.g. ``ignore_permissions``).
    """
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        raise ValueError(f"DocType “{doctype}” not found")
    payload = schema_values(meta, data)
    name = payload.get("name")
    if mode == "upsert":
        if exists is None:
            exists = bool(name) and bool(await documents.exists(doctype, str(name)))
        mode = "update" if exists else "insert"
    if mode == "insert":
        return "inserted", await documents.new_doc(doctype, payload, **kwargs)
    if not name:
        raise ValueError("name is required to update a document")
    changes = {k: v for k, v in payload.items() if k != "name"}
    return "updated", await documents.save_doc(doctype, str(name), changes, **kwargs)
