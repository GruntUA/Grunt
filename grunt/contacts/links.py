"""Records linked to many documents - contacts, addresses and the like.

A DocType whose Table field holds :class:`LinkedDocument` rows
(``link_doctype`` + ``link_name``) is a *linked record*: one Contact or
Address can belong to several documents at once. This module is the one
place that reads and changes those links. They are edited in the record's
own ``links`` table; the linked document lists them in its connections panel
(a ``DocTypeLink`` row via ``LinkedDocument.link_name``).

* :func:`fill_primary` / :func:`sync_primary` - the controllers' rule "one
  primary record of a kind per document" (the ``is_primary`` of a link row);
* :func:`linked_docs` - the records of a document, for print templates;
* :func:`drop_links` - a deleted document's link rows go, and a record left
  with no links goes with them (``grunt.core_pipeline.LinkedRecordsExtension``,
  after every delete, bulk ones included).
"""

from itertools import islice
from typing import Any

from sqlalchemy import Integer, and_, cast, func, select, update

from grunt.errors import not_found
from grunt.i18n import _
from grunt.local import require_session, system_context
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.permissions.rbac import permission_checker
lazy from grunt.document.api import documents

LINK_DOCTYPE = "LinkedDocument"

# Records of one document handed to a print template - more than a page holds.
_LIST_LIMIT = 100
# Values in one IN (...) - SQLite allows 999 parameters a statement.
_IN_CHUNK = 500


def links_field(meta: Any) -> str | None:
    """Fieldname of *meta*'s Table of ``LinkedDocument`` rows, if it has one."""
    for f in meta.fields:
        if f.has_trait("table") and f.options == LINK_DOCTYPE:
            return f.fieldname
    return None


async def _link_table() -> Any:
    meta = await doctype_registry.get_meta(LINK_DOCTYPE)
    if meta is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": LINK_DOCTYPE})
    return meta.table


async def _linked_names(target: str, field: str, doctype: str, name: str) -> dict[str, bool]:
    """``record name -> is primary`` of the *target* records linked to ``doctype/name``."""
    child = await _link_table()
    # MAX over a boolean is not defined in PostgreSQL - over 0/1 it is.
    primary = func.max(cast(child.c.is_primary, Integer))
    rows = (
        await require_session().execute(
            select(child.c.parent_name, primary)
            .where(
                child.c.parent_doctype == target,
                child.c.parent_field == field,
                child.c.link_doctype == doctype,
                child.c.link_name == name,
            )
            .group_by(child.c.parent_name)
            .order_by(primary.desc(), child.c.parent_name)  # the primary survives the limit
            .limit(_LIST_LIMIT)
        )
    ).all()
    return {str(r[0]): bool(r[1]) for r in rows}


async def linked_docs(target: str, doctype: str, name: str) -> list[dict[str, Any]]:
    """The *target* records linked to ``doctype/name`` in full (no child tables),
    primary first - for print templates. Empty when the user may not read
    *target* or it has no links table."""
    meta = await doctype_registry.get_meta(target)
    field = links_field(meta) if meta else None
    if meta is None or field is None or not await permission_checker.check(meta, "read"):
        return []
    primary = await _linked_names(target, field, doctype, name)
    if not primary:
        return []
    columns = [f.fieldname for f in meta.fields if f.fieldname in meta.table.c]
    found = await documents.get_list(
        target,
        filters={"name__in": list(primary)},
        fields=list(dict.fromkeys(["name", *columns])),
        limit=len(primary),
        include_total=False,
    )
    docs = [{**dict(r), "is_primary": primary.get(str(r["name"]), False)} for r in found]
    docs.sort(key=lambda d: not d["is_primary"])
    return docs


# Controllers


async def fill_primary(doc: Any) -> None:
    """``validate`` of a linked record: a link to a document that has no primary
    record of this kind yet is marked primary."""
    meta = await doctype_registry.get_meta(doc.doctype)
    field = links_field(meta) if meta else None
    if not field:
        return
    rows = getattr(doc, field, None) or []
    pending = [r for r in rows if not r.is_primary and r.link_name]
    if not pending:
        return
    child = await _link_table()
    session = require_session()
    for row in pending:
        taken = await session.scalar(
            select(func.count())
            .select_from(child)
            .where(
                child.c.parent_doctype == doc.doctype,
                child.c.parent_field == field,
                child.c.link_doctype == row.link_doctype,
                child.c.link_name == row.link_name,
                child.c.is_primary.is_(True),
                child.c.parent_name != (doc.id or ""),
            )
        )
        if not taken:
            row.is_primary = True


async def sync_primary(doc: Any) -> None:
    """``after_insert`` / ``after_save`` of a linked record: where it is primary
    for a document, no other record of its kind is."""
    meta = await doctype_registry.get_meta(doc.doctype)
    field = links_field(meta) if meta else None
    if not field or not doc.id:
        return
    primary = [
        (r.link_doctype, r.link_name)
        for r in (getattr(doc, field, None) or [])
        if r.is_primary and r.link_name
    ]
    if not primary:
        return
    child = await _link_table()
    session = require_session()
    for link_doctype, link_name in primary:
        await session.execute(
            update(child)
            .where(
                child.c.parent_doctype == doc.doctype,
                child.c.parent_field == field,
                child.c.link_doctype == link_doctype,
                child.c.link_name == link_name,
                child.c.parent_name != doc.id,
                child.c.is_primary.is_(True),
            )
            .values(is_primary=False)
        )


# Delete


async def drop_links(session: Any, doctype: str, names: list[str]) -> None:
    """The documents ``doctype/names`` are gone: their link rows go, and a
    linked record left without any link is deleted too."""
    if doctype == LINK_DOCTYPE or not names:
        return
    meta = await doctype_registry.get_meta(LINK_DOCTYPE)
    if meta is None:
        return
    child = meta.table
    owners: set[tuple[str, str]] = set()
    it = iter(names)
    while chunk := list(islice(it, _IN_CHUNK)):
        points_here = and_(child.c.link_doctype == doctype, child.c.link_name.in_(chunk))
        found = await session.execute(
            select(child.c.parent_doctype, child.c.parent_name).where(points_here).distinct()
        )
        owners.update((str(d), str(n)) for d, n in found.all())
        if owners:
            await session.execute(child.delete().where(points_here))

    for parent_doctype, parent_name in sorted(owners):
        left = await session.scalar(
            select(func.count())
            .select_from(child)
            .where(child.c.parent_doctype == parent_doctype, child.c.parent_name == parent_name)
        )
        if left:
            continue
        try:
            async with system_context(session):
                await documents.delete_doc(parent_doctype, parent_name)
        except Exception:
            log.warning(
                "linked_records.orphan_delete_failed",
                doctype=parent_doctype,
                name=parent_name,
                exc_info=True,
            )
