"""Document Connections - the "Links" tab / dashboard.

A DocType declares related document types via its ``links`` child table
(:class:`grunt.metadata.doctype.DocTypeLink`). For a given document this
service returns, per declared link, a live count and a short preview of the
documents on the other side - the data behind the form's "Зв'язки" panel and
its "+ Новий" shortcuts.

Two link shapes are supported:

* **direct** - ``link_doctype`` has a Link field ``link_fieldname`` pointing
  back at this document;
* **via child table** - ``parent_doctype`` (a child DocType) has the Link
  field ``link_fieldname``; the documents shown are the ``link_doctype``
  parents that own a matching child row. ``table_fieldname`` optionally pins
  which Table field on ``link_doctype`` holds those rows (and lets "+ New"
  preset that row). A DynamicLink field works too - its DocType field must
  name this document's DocType: contacts and addresses
  (``LinkedDocument.link_name`` in the ``links`` table).

The ``links`` table is authoritative: a DocType that declares no rows shows
no connection chips. Backlinks are never derived from reverse Link fields.
"""

from itertools import islice
from typing import Any

from sqlalchemy import select

from grunt.api.context import whitelist
from grunt.errors import not_found
from grunt.i18n import _
from grunt.local import require_session
from grunt.log import log
from grunt.metadata.doctype import DocTypeLink
from grunt.metadata.registry import doctype_registry
from grunt.permissions.guards import doc_guard
from grunt.permissions.rbac import permission_checker
lazy from grunt.document.api import documents

_PREVIEW_LIMIT = 5
# Parents of a via-child link handed to "view all" as a name filter.
_NAMES_LIMIT = 200
# Values in one IN (...) - SQLite allows 999 parameters a statement.
_IN_CHUNK = 500


async def _child_link_stats(
    link: DocTypeLink, doctype: str, doc_name: str
) -> tuple[int, list[dict[str, Any]], dict[str, Any]]:
    """Count + preview for a via-child-table link, and what the chip needs besides.

    When the child's field is a DynamicLink (``LinkedDocument.link_name``) its
    DocType field must name *doctype* too - ``X`` of another DocType is
    another document. The extras: ``names`` (the parents, for "view all")
    and ``preset`` (a new parent already holding the row, for "+ New").
    """

    session = require_session()
    child_dt = await doctype_registry.get_meta(link.parent_doctype or "")
    if child_dt is None:
        raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": link.parent_doctype})
    child_table = child_dt.table

    if link.link_fieldname not in child_table.c:
        return 0, [], {}

    where = [child_table.c[link.link_fieldname] == doc_name]
    if "parent_doctype" in child_table.c:
        # One child DocType serves several parents (LinkedDocument: Contact,
        # Address) - only rows of link_doctype's table count here.
        where.append(child_table.c.parent_doctype == link.link_doctype)
    if link.table_fieldname and "parent_field" in child_table.c:
        where.append(child_table.c.parent_field == link.table_fieldname)
    row: dict[str, Any] = {link.link_fieldname: doc_name}
    field = child_dt.get_field(link.link_fieldname)
    if field is not None and field.has_trait("dynamic_link") and field.options in child_table.c:
        where.append(child_table.c[field.options] == doctype)
        row[field.options] = doctype

    parents = select(child_table.c.parent_name).where(*where).distinct()
    found = [str(n) for n in (await session.execute(parents)).scalars().all()]
    # Only the parents the user may read: count, preview and "view all" alike.
    visible = await _readable(link.link_doctype, found)
    extra: dict[str, Any] = {"names": [r["name"] for r in visible[:_NAMES_LIMIT]]}
    if link.table_fieldname:
        extra["preset"] = {link.table_fieldname: [row]}
    return len(visible), visible[:_PREVIEW_LIMIT], extra


async def _readable(doctype: str, names: list[str]) -> list[dict[str, Any]]:
    """``{name, title}`` of the *names* the user may read, most recent first
    (within each chunk of names)."""
    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
    title_field = dt.title_field or "name"
    fields = ["name"] if title_field == "name" else ["name", title_field]
    rows: list[Any] = []
    it = iter(names)
    while chunk := list(islice(it, _IN_CHUNK)):
        rows += await documents.get_list(
            doctype,
            filters={"name__in": chunk},
            fields=fields,
            limit=len(chunk),
            include_total=False,
        )
    return [{"name": r["name"], "title": r.get(title_field) or r["name"]} for r in rows]


async def _direct_link_stats(link: DocTypeLink, doc_name: str) -> tuple[int, list[dict[str, Any]]]:
    """Count + preview for a direct reverse-Link link."""
    filters = {link.link_fieldname: doc_name}
    total = await documents.count(link.link_doctype, filters=filters, respect_permissions=True)

    link_dt = await doctype_registry.get_meta(link.link_doctype)
    if link_dt is None:
        raise ValueError(_("DocType “%(doctype)s” not found") % {"doctype": link.link_doctype})
    title_field = link_dt.title_field or "name"
    fields = ["name"] if title_field == "name" else ["name", title_field]
    rows = await documents.get_list(
        link.link_doctype,
        filters=filters,
        fields=fields,
        limit=_PREVIEW_LIMIT,
        order_by="modified_at",
        order="desc",
        include_total=False,
    )
    preview = [{"name": r["name"], "title": r.get(title_field) or r["name"]} for r in rows]
    return int(total), preview


@whitelist(method="GET")
async def get_connections(doctype: str, doc_id: str) -> dict[str, Any]:
    """Return grouped connection stats for one document.

    Shape::

        {
          "groups": [
            {"name": "", "links": [
              {"link_doctype": "IssueOrder", "label": "Видатковий ордер",
               "fieldname": "asset", "via_child": false, "count": 3,
               "preview": [{"name": "IO-0001", "title": "…"}], "filter_key": "asset"}
            ]}
          ]
        }
    """
    await doc_guard(doctype, doc_id)  # permission check

    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
    doc_name = dt.name if dt.is_singleton else doc_id
    # The `links` table is authoritative. A DocType that declares no rows shows
    # no connection chips - backlinks are never derived from reverse Link fields.
    links = [link for link in (dt.links or []) if not link.hidden]

    groups: dict[str, list[dict[str, Any]]] = {}
    for link in links:
        extra: dict[str, Any] = {}
        link_dt = await doctype_registry.get_meta(link.link_doctype)
        if link_dt is None or not await permission_checker.check(link_dt, "read"):
            continue  # no chip for documents the user may not read at all
        try:
            if link.parent_doctype:
                count, preview, extra = await _child_link_stats(link, doctype, doc_name)
            else:
                count, preview = await _direct_link_stats(link, doc_name)
        except Exception:
            log.exception("connections.link_error", doctype=doctype, link_doctype=link.link_doctype)
            continue

        groups.setdefault(link.group or "", []).append(
            {
                "link_doctype": link.link_doctype,
                "label": link.label or link_dt.label or link.link_doctype,
                "fieldname": link.link_fieldname,
                "via_child": bool(link.parent_doctype),
                "count": count,
                "preview": preview,
                **extra,
            }
        )

    return {"groups": [{"name": name, "links": items} for name, items in groups.items()]}
