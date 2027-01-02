"""History/Activity RPC methods (``/api/v1/method/...``).

RPC: grunt.api.v1.document.history.get_versions
RPC: grunt.api.v1.document.history.restore_version
RPC: grunt.api.v1.document.history.get_activity_log
RPC: grunt.api.v1.document.history.get_timeline
"""

from typing import Any

from fastapi import HTTPException

from grunt.activity import record_activity
from grunt.api.context import whitelist
from grunt.document.versioning import version_service
from grunt.email.doctypes.EmailAttachment.email_attachment import EmailAttachment
from grunt.errors import not_found
from grunt.i18n import _
from grunt.local import require_session, user_id
from grunt.metadata.registry import doctype_registry
from grunt.permissions.guards import doc_guard
lazy from grunt.activity.reactions import reactions_for
lazy from grunt.auth.addresses import users_for_addresses
lazy from grunt.auth.user_display import resolve_users
lazy from grunt.document.api import documents
lazy from grunt.email.inbound import sender_address
lazy from grunt.integrations.suggestions import source_titles


@whitelist(method="GET")
async def get_versions(doctype: str, doc_id: str) -> list[dict[str, Any]]:
    """Return version history for a document."""
    # Ensure document exists and user has access
    await doc_guard(doctype, doc_id)

    return await version_service.get_versions(require_session(), doctype, doc_id)


@whitelist(method="POST")
async def restore_version(doctype: str, doc_id: str, version_id: str) -> dict[str, Any]:
    """Restore a document to a previous version."""
    # Get current doc and verify access
    current_doc = await documents.get_doc(doctype, doc_id)

    session = require_session()
    target = await version_service.get_version(session, version_id)
    if target is None:
        raise HTTPException(status_code=404, detail=_("Version not found"))
    if target["ref_doctype"] != doctype or target["doc_id"] != doc_id:
        raise HTTPException(
            status_code=400, detail=_("The version does not belong to this document")
        )

    # Get all versions for this doc
    all_versions = await version_service.get_versions(session, doctype, doc_id)

    # Build restore data
    restore_data = version_service.build_restore_data(current_doc, all_versions, target["version"])

    # Apply as a regular update

    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})

    update_fields = {}
    # A registration is not undone: the number and its date stay.
    registered = {meta.number_field}
    if meta.number_field and current_doc.get(meta.number_field):
        registered.add(meta.number_date_field)
    for field in meta.get_physical_fields():
        if field.fieldname in registered:
            continue
        # A secret is not in the history, and what the read above gave may be a mask.
        if field.fieldname in restore_data and field.fieldname not in meta.secret_fieldnames:
            update_fields[field.fieldname] = restore_data[field.fieldname]

    result = await documents.save_doc(doctype, doc_id, update_fields)

    # Add audit log - via the shared write path (grunt.activity.record_activity),
    # not a raw documents.new_doc("ActivityLog", ...) call: ActivityLog.create is
    # restricted to System Manager to keep the audit trail tamper-proof, and
    # record_activity is the one path that's allowed to write as any user.

    await record_activity(
        doctype,
        doc_id,
        "Restore",
        user=user_id(),
        details={"to_version": target["version"]},
    )

    return {"document": result, "restored_to_version": target["version"]}


@whitelist(method="GET")
async def get_activity_log(doctype: str, doc_id: str, per_page: int = 10) -> list[dict[str, Any]]:
    """Return the activity log for a document."""
    await doc_guard(doctype, doc_id)

    per_page = max(1, min(per_page, 100))

    entries = await documents.get_list(
        "ActivityLog",
        filters={"ref_doctype": doctype, "doc_id": doc_id},
        order_by="created_at",
        order="desc",
        limit=per_page,
    )

    return [
        {
            "name": str(e["name"]),
            "action": e.get("action"),
            "user": e.get("user"),
            "details": e.get("details"),
            "created_at": str(e["created_at"]) if e.get("created_at") else None,
        }
        for e in entries
    ]


async def _email_items(doctype: str, doc_id: str) -> list[dict[str, Any]]:
    """The document's correspondence (``EmailMessage`` with this ref) - seen by
    whoever may read the document, like its comments."""
    rows = await documents.get_list(
        "EmailMessage",
        filters={"ref_doctype": doctype, "ref_name": doc_id},
        fields=[
            "name",
            "direction",
            "status",
            "subject",
            "sender",
            "recipients",
            "cc",
            "body_html",
            "body_text",
            "message_date",
            "created_at",
            "is_auto_reply",
            "error_message",
        ],
        limit=500,
        ignore_permissions=True,
    )
    files: dict[str, list[dict[str, Any]]] = {}
    if rows:
        for a in await EmailAttachment.get_list(
            filters={"parent_name__in": [str(r["name"]) for r in rows]},
            fields=["parent_name", "filename", "file"],
            limit=5000,
            ignore_permissions=True,
        ):
            files.setdefault(str(a.parent_name), []).append(
                {"filename": a.get("filename"), "file": a.get("file")}
            )
    # A letter from an account is shown as that person (#357); an outside
    # sender stays an address (``sender`` keeps the header either way).
    senders = [sender_address(r.get("sender")) for r in rows]
    accounts = await users_for_addresses(s for s in senders if s)
    items = []
    for r, sender in zip(rows, senders, strict=True):
        items.append(
            {
                "type": "email",
                "name": str(r["name"]),
                "direction": r.get("direction"),
                "status": r.get("status"),
                "subject": r.get("subject"),
                "sender": r.get("sender"),
                "recipients": r.get("recipients"),
                "cc": r.get("cc"),
                "content": r.get("body_html") or r.get("body_text") or "",
                "is_auto_reply": bool(r.get("is_auto_reply")),
                "error_message": r.get("error_message"),
                "attachments": files.get(str(r["name"]), []),
                "user": accounts.get(sender, sender) if sender else sender,
                "message_date": str(r["message_date"]) if r.get("message_date") else None,
                "created_at": str(r["created_at"]) if r.get("created_at") else None,
            }
        )
    return items


@whitelist(method="GET")
async def get_timeline(doctype: str, doc_id: str) -> list[dict[str, Any]]:
    """Return a merged timeline of activity, field-value versions, comments and letters."""
    await doc_guard(doctype, doc_id)

    dt = await doctype_registry.get_meta(doctype)
    track_changes = bool(dt and dt.track_changes)

    act_rows = await documents.get_list(
        "ActivityLog", filters={"ref_doctype": doctype, "doc_id": doc_id}, limit=1000
    )

    comment_rows = await documents.get_list(
        "Comment", filters={"reference_doctype": doctype, "reference_id": doc_id}, limit=1000
    )

    items: list[dict[str, Any]] = []
    for r in act_rows:
        action = r.get("action")
        # When versions are tracked, each "Update" is reported as a richer
        # "version" item below (with the actual old/new values) - skip the
        # plain field-name-only entry to avoid showing the same edit twice.
        if track_changes and action in ("Update", "update"):
            continue
        items.append(
            {
                "type": "activity",
                "name": str(r["name"]),
                "action": action,
                "user": r.get("user"),
                "details": r.get("details"),
                "created_at": str(r["created_at"]) if r.get("created_at") else None,
            }
        )

    if track_changes:
        versions = await version_service.get_versions(require_session(), doctype, doc_id)
        for v in versions:
            items.append(
                {
                    "type": "version",
                    "name": v["id"],
                    "version": v["version"],
                    "changes": v["changes"],
                    "user": v["user"],
                    "source": v.get("source"),
                    "created_at": v["created_at"],
                }
            )

    for r in comment_rows:
        items.append(
            {
                "type": "comment",
                "name": str(r["name"]),
                "content": r.get("content"),
                "comment_type": r.get("comment_type"),
                "parent_comment": r.get("parent_comment") or None,
                "user": r.get("owner"),
                "created_at": str(r["created_at"]) if r.get("created_at") else None,
            }
        )

    items.extend(await _email_items(doctype, doc_id))

    reactions = await reactions_for([str(r["name"]) for r in comment_rows])
    for i in items:
        if i["type"] == "comment":
            i["reactions"] = reactions.get(i["name"], [])

    # Display names/avatars of the authors, so the UI needn't list all users.
    people = await resolve_users(i.get("user") for i in items)
    for i in items:
        person = people.get(i.get("user") or "")
        i["user_name"] = person.name if person else None
        i["user_avatar"] = person.avatar if person else None
    # An integration that wrote or suggested a change, by its app's title.
    titles = await source_titles(i.get("source") for i in items)
    for i in items:
        if i.get("source"):
            i["source_title"] = titles.get(i["source"]) or i["source"]

    items.sort(key=lambda x: x["created_at"] or "")
    return items
