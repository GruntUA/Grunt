"""Claim pending uploads a saved document refers to.

A file uploaded from a form before the document has an id (a new record, or
an image dropped into a rich-text field) is stored as a *pending* attachment:
``attached_to_doctype`` set, ``attached_to_id`` empty. When the document is
saved, every pending file of that DocType that one of its file-bearing fields
(Attach, Image, RichText - child-table rows included) points at is bound to
it, so the file shows among the document's attachments and inherits its
permissions.

The saving user's own library files that are attached to nothing are claimed
the same way (they stay in their folder): otherwise a file picked from one's
library into a letter would stay private to the uploader, and the letter's
readers would get a link they can't open. Files of another document, another
DocType's pending uploads and someone else's files are merely *referenced*.

A DocType with ``public_attachments`` is website content: linking a file from
it publishes the file - every referenced file the saving user can read becomes
``is_public``, so site visitors can download it by its plain URL (a file from
someone's private folder included; it stays out of other people's lists).
With ``is_published_field`` set, only a published document does that.
A DocType with ``force_private_attachments`` is the opposite: a public file
it claims (one picked from the user's library) is made private, and its files
are never published by website content that links them.
An Attach / Image field with ``make_attachment_public`` publishes the files
it links in any other DocType, as ``public_attachments`` does for all of them.

When an edit drops a file from those fields (a replaced cover, an image cut
from the text), the file stops being the document's: it is detached and stays
in the library, where it can be deleted (``File.before_delete`` refuses files
attached to an existing document). Version history only remembers the link.
Attachments the document never referenced from a field are left alone.

A quick upload (``DocField.quick_upload``) made before the document had an id
waits in the uploader's *Attachments / <DocType>* folder; the claim moves it
into the document's own folder (:mod:`grunt.storage.attachments`, called by
the stage in :mod:`grunt.core_events` - this module sits below the documents
layer and can't reach it).
"""

import re
from typing import Any

from grunt.db.api import GruntDB
from grunt.log import log
from grunt.metadata.registry import doctype_registry
lazy from grunt.permissions.rbac import permission_checker

_db = GruntDB()  # stateless: reads through the context's session

# RichText holds any number of file URLs in its HTML ("file" fields hold one).
_FILE_HTML_TYPES = frozenset({"RichText"})
_FILE_ID = re.compile(r"get_content\?file_id=([A-Za-z0-9_-]+)")


def file_ids_in(value: Any) -> set[str]:
    """``File`` ids behind every ``get_content?file_id=…`` URL in *value*."""
    return set(_FILE_ID.findall(value)) if isinstance(value, str) else set()


async def referenced_file_ids(
    doctype: str, doc: dict[str, Any], *, public_fields: bool = False
) -> set[str]:
    """File ids the document's Attach / Image / RichText fields point at.

    ``public_fields`` - only those of Attach / Image fields with
    ``make_attachment_public``."""
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        return set()
    ids: set[str] = set()
    for field in meta.fields:
        value = doc.get(field.fieldname)
        if public_fields:
            if field.has_trait("file") and field.make_attachment_public:
                ids |= file_ids_in(value)
        elif field.has_trait("file") or field.fieldtype in _FILE_HTML_TYPES:
            ids |= file_ids_in(value)
        if field.has_trait("table") and field.options and isinstance(value, list):
            for row in value:
                if isinstance(row, dict):
                    ids |= await referenced_file_ids(
                        field.options, row, public_fields=public_fields
                    )
    return ids


async def claim_referenced_files(**kwargs: Any) -> list[str]:
    """``after_save`` stage: bind the user's pending uploads to the saved document.

    Returns the referenced file ids when it bound any (``[]`` otherwise) - the
    stage files the quick uploads among them (grunt.core_events)."""
    doctype, doc, user = kwargs.get("doctype"), kwargs.get("doc"), kwargs.get("user")
    if not doctype or doctype == "File" or not isinstance(doc, dict) or not doc.get("name"):
        return []
    email = user  # lifecycle events carry the email
    if not email:
        return []
    meta = await doctype_registry.get_meta(doctype)
    if meta is None or meta.is_child or not meta.has_table:
        return []
    ids = await referenced_file_ids(doctype, doc)
    if not ids:
        return []
    published = not meta.is_published_field or doc.get(meta.is_published_field)
    if meta.public_attachments and published:
        await _publish(ids, user)
    elif (
        published
        and not meta.force_private_attachments
        # Fields with make_attachment_public (a cover, a logo) publish their
        # files even in a DocType that keeps attachments private.
        and (public_ids := await referenced_file_ids(doctype, doc, public_fields=True))
    ):
        await _publish(public_ids, user)
    if meta.force_private_attachments:
        # The files about to become this document's (the two claims below):
        # a public one picked from the user's library goes private with them.
        for owner in ({"attached_to_doctype": doctype}, {"attached_to_doctype__is": "not set"}):
            await _db.bulk_update(
                "File",
                {
                    "name__in": sorted(ids),
                    **owner,
                    "attached_to_id__is": "not set",
                    "uploaded_by": email,
                    "is_public": True,
                },
                {"is_public": False},
            )
    claimed = await _db.bulk_update(
        "File",
        {
            "name__in": sorted(ids),
            "attached_to_doctype": doctype,
            "attached_to_id__is": "not set",
            "uploaded_by": email,
        },
        {"attached_to_id": str(doc["name"])},
    )
    # The user's own library files that no document holds yet.
    claimed += await _db.bulk_update(
        "File",
        {
            "name__in": sorted(ids),
            "attached_to_doctype__is": "not set",
            "attached_to_id__is": "not set",
            "uploaded_by": email,
        },
        {"attached_to_doctype": doctype, "attached_to_id": str(doc["name"])},
    )
    if claimed:
        log.debug("storage.files_claimed", doctype=doctype, doc_id=doc["name"], count=claimed)
    return sorted(ids) if claimed else []


async def release_dropped_files(
    doctype: str, before: dict[str, Any], after: dict[str, Any]
) -> None:
    """Detach the files *before* referenced and *after* no longer does.

    Called after an update; only files attached to this very document move.
    """
    if doctype == "File" or not before.get("name"):
        return
    dropped = await referenced_file_ids(doctype, before) - await referenced_file_ids(doctype, after)
    if not dropped:
        return
    released = await _db.bulk_update(
        "File",
        {
            "name__in": sorted(dropped),
            "attached_to_doctype": doctype,
            "attached_to_id": str(before["name"]),
        },
        {"attached_to_doctype": None, "attached_to_id": None},
    )
    if released:
        log.debug("storage.files_released", doctype=doctype, doc_id=before["name"], count=released)


async def _publish(ids: set[str], user: str | None) -> None:
    """Make the private files among *ids* that *user* may read public."""

    meta = await doctype_registry.get_meta("File")
    if meta is None:
        return
    rows = await _db.get_all("File", filters={"name__in": sorted(ids)}, fields=["*"], limit=None)
    readable = [
        r.name
        for r in rows
        if not r.is_public
        and not await _kept_private(r.attached_to_doctype)
        and await permission_checker.check(meta, "read", r, user=user)
    ]
    if readable:
        await _db.bulk_update("File", {"name__in": readable}, {"is_public": True})
        log.debug("storage.files_published", count=len(readable))


async def _kept_private(doctype: str | None) -> bool:
    """Whether files of *doctype* stay private (``force_private_attachments``):
    linking one from website content must not publish it."""
    if not doctype:
        return False
    meta = await doctype_registry.get_meta(doctype)
    return bool(meta and meta.force_private_attachments)
