"""Document share whitelisted methods."""

from datetime import UTC, datetime
from typing import Any

from fastapi import Request

from grunt.api.context import whitelist
from grunt.db.api import GruntDB
from grunt.errors import throw
from grunt.i18n import _
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.site import maintenance
lazy from grunt.document.api import documents
lazy from grunt.storage.signing import sign_all_file_urls

_db = GruntDB()  # stateless: reads through the context's session


@whitelist(method="GET", allow_guest=True)
async def get_shared_document(token: str, request: Request | None = None) -> dict[str, Any]:
    """Return a publicly shared document by token. No authentication required."""
    # Use SYSTEM_USER for db queries since we are in guest mode
    shares = await _db.get_all(
        "DocumentShare",
        filters={"token": token, "is_active": True},
        limit=1,
    )

    if not shares:
        throw(_("The link was not found or has been deactivated"), "NOT_FOUND")

    share = shares[0]

    # Check expiry
    expires_at = share.expires_at
    if expires_at:
        if isinstance(expires_at, str):
            try:
                expires_at = datetime.fromisoformat(expires_at)
            except ValueError:
                expires_at = None
        if expires_at:
            exp = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
            if exp < datetime.now(UTC):
                throw(_("The link has expired"), "GONE")

    doctype_name = share.doctype_name
    doc_id = share.doc_id

    # Fetch without permission guards - this is a guest-accessible share link
    dt = await doctype_registry.get_meta(doctype_name)
    if dt is None:
        throw(_("DocType not found"), "NOT_FOUND")
    doc = await _db.get_doc(doctype_name, doc_id)

    if not doc:
        throw(_("Document not found"), "NOT_FOUND")

    # Increment view count (best-effort); a HEAD request shows nothing - no view.
    # Nor while the site is read-only (maintenance mode).
    if (request is None or request.method != "HEAD") and not maintenance.is_active():
        try:
            current = int(share.get("view_count") or 0)
            # A counter the viewer bumps, not an edit of the share by them.
            await _db.set_value("DocumentShare", share["name"], "view_count", current + 1)
        except Exception:
            log.exception("suppressed_error")

    meta = dt
    visible_fields = [
        {"fieldname": f.fieldname, "label": f.label, "fieldtype": f.fieldtype}
        for f in meta.get_visible_fields()
    ]

    doc_out = {k: (str(v) if v is not None else None) for k, v in doc.items()}
    await _inject_top_level_link_labels(meta, doc_out)

    # The share token authorises this whole document (and its attachments) for a
    # guest who has no user to permission-check per file, so sign every file URL
    # in the payload. Bounded to our own relative URLs, so it cannot sign a link
    # to another host.
    payload = sign_all_file_urls(
        {
            "doctype": doctype_name,
            "doctype_label": dt.label,
            "doc_id": doc_id,
            "expires_at": share.expires_at,
            "doc": doc_out,
            "fields": visible_fields,
        }
    )
    return payload


async def _inject_top_level_link_labels(meta: Any, doc: dict[str, Any]) -> None:
    """Add ``fieldname__label`` for every Link field present on *doc*.

    The share page is rendered server-side with no client JS to resolve link
    labels itself (unlike the app's ``Link`` field component), so it needs the
    display label baked into the response.
    """
    link_fields = [f for f in meta.doc.fields if f.has_trait("link") and f.options]
    for lf in link_fields:
        raw = doc.get(lf.fieldname)
        if not raw:
            continue
        target_dt = await doctype_registry.get_meta(lf.options)
        if target_dt is None:
            continue

        title_field = target_dt.get_title_field()
        row = await _db.get_value(lf.options, raw, [title_field], as_dict=True)
        if row:
            doc[f"{lf.fieldname}__label"] = str(row.get(title_field) or raw)


@whitelist(method="POST")
async def create_share(
    doctype_name: str,
    doc_id: str,
    expires_at: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Create a new document share link. Authenticated users only."""
    if not doctype_name or not doc_id:
        throw(_("doctype_name and doc_id are required"), "VALIDATION_ERROR")

    doc = await documents.new_doc(
        "DocumentShare",
        {
            "doctype_name": doctype_name,
            "doc_id": doc_id,
            "expires_at": expires_at,
            "is_active": True,
            "note": note,
        },
    )

    return {"name": doc.name, "token": doc.token}
