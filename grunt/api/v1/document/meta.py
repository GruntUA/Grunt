"""Cross-document metadata RPC methods (``/api/v1/method/...``).

RPC: grunt.api.v1.document.meta.get_backlinks
RPC: grunt.api.v1.document.meta.get_sidebar
RPC: grunt.api.v1.document.meta.get_preview
RPC: grunt.api.v1.document.meta.get_field_years
"""

from datetime import date
from typing import Any

from fastapi import HTTPException

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.i18n import _
from grunt.local import require_session, user_id
from grunt.metadata.registry import doctype_registry
lazy from grunt.activity.doctypes.DocFollow.doc_follow import DocFollow
lazy from grunt.activity.milestones import history as milestone_history
lazy from grunt.auth.user_display import resolve_users
lazy from grunt.document import collection, delete_impact
lazy from grunt.document.api import documents
lazy from grunt.document.doctypes.DocTag.doc_tag import DocTag
lazy from grunt.document.links import link_service
lazy from grunt.document.sidebar import collect_sections
lazy from grunt.document.titles import resolve_reference_titles
lazy from grunt.permissions.doctypes.SharedWith.shared_with import SharedWith
lazy from grunt.permissions.guards import doc_guard, read_guard
lazy from grunt.permissions.rbac import permission_checker
lazy from grunt.permissions.types import PermissionAction
lazy from grunt.site.doctypes.Bookmark.bookmark import Bookmark
lazy from grunt.tasks.doctypes.Reminder.reminder import Reminder
lazy from grunt.tasks.doctypes.ToDo.to_do import ToDo


def _iso(value: Any) -> str | None:
    """A typed row's date / datetime (stored values) as the API's ISO string."""
    if not value:
        return None
    return value.isoformat() if isinstance(value, date) else str(value)


def _is_secret(meta: Any, fieldname: str | None) -> bool:
    field = meta.get_field(fieldname) if fieldname else None
    return bool(field and field.is_secret)


async def _optional(coro: Any, fallback: Any) -> Any:
    """Await *coro*, returning *fallback* if it fails with a permission error.

    The sidebar bundles several auxiliary sections (assignees, shares, tags,
    bookmark). A viewer who lacks read on one of those system DocTypes should
    just get an empty section - not a failed sidebar and a stray "access
    denied" toast.
    """

    try:
        return await coro
    except HTTPException as exc:
        if exc.status_code == 403:
            return fallback
        raise


@whitelist(method="GET")
async def get_field_years(doctype: str, fieldname: str) -> list[int]:
    """Years present in a Date/Datetime field, newest first (year quick filter)."""

    _dt, user, hidden_fields = await read_guard(doctype)
    if fieldname in hidden_fields:
        return []
    return await collection.field_years(require_session(), doctype, user, fieldname)


@whitelist(method="GET")
async def get_backlinks(doctype: str, doc_id: str) -> list[dict[str, Any]]:
    """Return all documents that link to this document (backlinks).

    Each row carries ``title`` - the source document's title_field value
    (permission-aware, one query per source DocType), falling back to its id.
    """

    # Permission verification
    await documents.get_doc(doctype, doc_id)

    rows = await link_service.get_backlinks(require_session(), doctype, doc_id)
    refs = [(r["source_doctype"], r["source_id"]) for r in rows]
    titles = await resolve_reference_titles(refs)
    return [
        {**r, "title": str(titles.get(ref) or r["source_id"])}
        for r, ref in zip(rows, refs, strict=True)
    ]


@whitelist(method="POST")
async def get_delete_impact(
    doctype: str,
    doc_id: str | None = None,
    doc_ids: list[str] | None = None,
    link_actions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Summarise what references the given document(s) - see grunt.document.delete_impact.

    ``link_actions`` - the choices made so far for the fields that ask
    (``{"<DocType>.<field>": "clear" | "cascade" | "keep"}``).
    """

    ids = list(doc_ids) if doc_ids else ([doc_id] if doc_id else [])
    for one in ids:
        await doc_guard(doctype, one)  # permission check per id

    return await delete_impact.get_delete_impact(
        require_session(), doctype, ids, link_actions=link_actions
    )


@whitelist(method="GET")
async def get_copy(doctype: str, doc_id: str) -> dict[str, Any]:
    """The values a duplicate of the document starts with (the form's
    "Duplicate"): ``grunt.copy_data`` - no standard columns, ``no_copy`` fields
    or workflow state. Reading the document is checked; creating the copy is
    checked when it's saved."""
    return await documents.copy_data(doctype, doc_id)


@whitelist(method="GET")
async def get_preview(doctype: str, doc_id: str) -> dict[str, Any] | None:
    """Link hover card: title, image and the ``in_preview`` fields of a document.

    ``None`` when the DocType has ``show_preview_popup`` off or the reader
    can't see the document. Without ``in_preview`` fields the required
    ones are shown instead (as Frappe does).
    """
    meta = await doctype_registry.get_meta(doctype)
    if meta is None or not meta.doc.show_preview_popup:
        return None

    guard = await _optional(read_guard(doctype), None)
    if guard is None:
        return None
    hidden: frozenset[str] = guard[2]
    # Only what the reader may see is asked for, so the row holds every field named.
    physical = [
        f for f in meta.get_physical_fields() if not f.is_secret and f.fieldname not in hidden
    ]
    fields = [f for f in physical if f.in_preview] or [f for f in physical if f.required]
    title_field = meta.get_title_field()
    if title_field in hidden or _is_secret(meta, title_field):
        title_field = "name"
    image_field = meta.get_image_field()
    if image_field in hidden or _is_secret(meta, image_field):
        image_field = None
    fieldnames = {"name", title_field, *(f.fieldname for f in fields)}
    if image_field:
        fieldnames.add(image_field)

    rows = await _optional(
        documents.get_list(
            doctype,
            filters={"name": doc_id},
            fields=sorted(fieldnames),
            limit=1,
            include_total=False,
        ),
        [],
    )
    if not rows:
        return None
    row = rows[0]
    return {
        "name": str(row.name or doc_id),
        "title": str(row[title_field] or doc_id),
        "image": row[image_field] if image_field else None,
        "row": dict(row),
        "fields": [
            {
                "fieldname": f.fieldname,
                "label": _(f.label or f.fieldname),
                "fieldtype": f.fieldtype,
                "options": f.options,
                "appearance": f.appearance,
                "max_value": f.max_value,
            }
            for f in fields
            if f.fieldname not in (title_field, image_field)
        ],
    }


@whitelist(method="GET")
async def get_sidebar(doctype: str, doc_id: str) -> dict[str, Any]:
    """Return the whole document-sidebar payload in one round-trip.

    Bundles assignees, shares, tags, the current user's bookmark, what
    the user may add (``perms``) and the ``sidebar_sections`` rows
    (``properties`` and ``sections``, see grunt.document.sidebar), so
    the desk sidebar needs a single request instead of one per section.
    """

    doc = await documents.get_doc(doctype, doc_id, expand=[])  # also the permission check

    ref = {"reference_doctype": doctype, "reference_id": doc_id}

    # Auxiliary sections - independent of each other and of the doc load
    # above, but all run on the one request-scoped AsyncSession, which
    # SQLAlchemy does not allow to be driven from concurrent coroutines
    # (asyncio.gather here would race two queries onto the same session
    # and raise IllegalStateChangeError under load) - so fetch them one
    # at a time. A viewer who can't read one of these system DocTypes
    # just gets an empty section, not a broken sidebar. Typed rows: a field
    # hidden from the reader reads as None, and no COUNT(*) per section.
    assignees = await _optional(
        ToDo.get_list(
            filters={**ref, "status__in": ["Open", "In Progress"]},
            order_by="created_at",
            order="asc",
            limit=100,
        ),
        [],
    )
    shares = await _optional(
        SharedWith.get_list(filters=ref, order_by="created_at", order="asc", limit=100), []
    )
    tags = await _optional(
        DocTag.get_list(filters=ref, order_by="created_at", order="asc", limit=100), []
    )
    bookmarks = await _optional(Bookmark.get_list(filters={**ref, "owner": user_id()}, limit=1), [])
    follows = await _optional(
        DocFollow.get_list(filters={**ref, "user": user_id()}, fields=["name"], limit=1), []
    )

    milestones = await _optional(milestone_history(doctype, doc_id), [])

    reminders = await _optional(
        Reminder.get_list(
            filters={
                "reference_doctype": doctype,
                "reference_name": doc_id,
                "owner": user_id(),
                "notified": False,
            },
            fields=["name", "remind_at", "description"],
            order_by="remind_at",
            order="asc",
            limit=20,
        ),
        [],
    )

    acting_user()  # 401 without a user, as before
    dt = await doctype_registry.get_meta(doctype)

    async def can(target: str, action: PermissionAction, row: dict | None = None) -> bool:
        meta = dt if target == doctype else await doctype_registry.get_meta(target)
        return meta is not None and await permission_checker.check(meta, action, row)

    # The same checks the add endpoints enforce, so the UI hides what would be refused.
    perms = {
        "assign": await can("ToDo", "create"),
        # Share with people: at Read at least; Write only with write access too.
        "share": dt is not None and await permission_checker.can_share(dt, doc, level="Read"),
        "share_write": dt is not None and await permission_checker.can_share(dt, doc),
        "tag": await can("DocTag", "create"),
    }
    collected = await collect_sections(doctype, doc_id, doc)

    bookmark = (
        {**bookmarks[0].data, "created_at": _iso(bookmarks[0].created_at)} if bookmarks else None
    )

    # Resolve display names/avatars for everyone referenced in the sidebar.
    referenced = [
        doc.owner,
        doc.modified_by,
        *(r.assigned_to for r in assignees),
        *(r.user for r in shares),
    ]
    # Keyed by User id; shown by name, else the address.
    people = {
        k: {"name": v.name, "email": v.email, "avatar": v.avatar}
        for k, v in (await resolve_users(referenced)).items()
    }

    return {
        "assignees": [
            {
                "name": str(r.name),
                "assigned_to": r.assigned_to,
                "description": r.description,
                "created_at": _iso(r.created_at),
                "status": r.status,
                "priority": r.priority,
                "due_date": r.due_date,
                "is_overdue": bool(r.is_overdue),
            }
            for r in assignees
        ],
        "shares": [
            {
                "name": str(r.name),
                "user": r.user,
                "role": r.role,
                "user_group": r.user_group or None,
                "everyone": bool(r.everyone),
                "permission": r.permission,
                "can_reshare": bool(r.can_reshare),
                "valid_to": _iso(r.valid_to),
            }
            for r in shares
        ],
        "tags": [{"name": str(r.name), "tag": r.tag} for r in tags],
        "bookmark": bookmark,
        "follow": {"name": str(follows[0].name)} if follows else None,
        "people": people,
        "perms": perms,
        "properties": collected["properties"],
        "sections": collected["sections"],
        "reminders": [
            {
                "name": str(r.name),
                "remind_at": _iso(r.remind_at),
                "description": r.description,
            }
            for r in reminders
        ],
        "milestones": [
            {
                "name": str(m.name),
                "field": m.track_field,
                "value": m.value,
                "entered_at": _iso(m.entered_at),
                "left_at": _iso(m.left_at),
                "duration_hours": m.duration_hours,
                "approximate": bool(m.approximate),
            }
            for m in milestones
        ],
    }
