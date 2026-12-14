from typing import Any

import httpx2
from fastapi import HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import String, cast, or_, select

from grunt.api.context import whitelist
from grunt.db.api import GruntDB
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.local import require_session, session_user, user_id
from grunt.storage import files, quota
from grunt.storage.backends import FileTooLargeError, get_storage_backend
from grunt.storage.cloud.files import blob_path
from grunt.storage.signing import verify
from grunt.storage.thumbnails import THUMB_MIMETYPE, THUMB_WIDTH, WEB_WIDTHS, can_thumbnail
lazy from grunt.auth.users import get_users_by_ids
lazy from grunt.document.api import documents
lazy from grunt.document.meta import Meta
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.permissions.rbac import permission_checker
lazy from grunt.storage.attachments import attachments_folder, require_attach_access
lazy from grunt.storage.doctypes.FileFolder.file_folder import require_folder_write
lazy from grunt.storage.references import file_ids_in, referenced_file_ids
lazy from grunt.storage.remote import RemoteFileError, fetch_file

_db = GruntDB()  # stateless: reads through the context's session


class File(Document):
    """DocType controller for File.

    A row is metadata over a content-addressed blob (``content_hash``): the
    blob outlives the row and is dropped by the storage garbage collector
    (grunt.storage.gc) once nothing - trash included - refers to it.
    """

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    file_name: str  # File name
    folder: str | None = None  # Folder
    file_url: str | None = None  # File URL
    thumbnail_url: str | None = None  # Thumbnail
    file_size: int | None = None  # Size
    content_type: str | None = None  # Content type
    is_compressed: bool | None = None  # Compressed
    original_size: int | None = None  # Original size (bytes)
    content_hash: str | None = None  # Content hash (SHA-256)
    uploaded_by: str | None = None  # Uploaded by
    is_public: bool | None = None  # Public
    storage_remote: str | None = None  # In cloud storage
    attached_to_doctype: str | None = None  # Document DocType
    attached_to_id: str | None = None  # Document ID

    # end: auto-generated types

    _prev_folder: str | None = None

    async def before_save(self) -> None:
        """Filing into a folder needs write access to it and room in its space.

        Moving keeps ``is_public``: a file is published by the website content
        that links it (see :mod:`grunt.storage.references`), not by its folder,
        so tidying an image into another folder must not break a published page.
        Approved by the site owner (maks4a@gmail.com), 2026-10-09."""
        await self._check_attach()
        await self._keep_private()
        if not self.folder:
            return
        if self.id and self._prev_folder is None:
            self._prev_folder = await _db.get_value("File", self.id, "folder") or ""
        if self.folder == self._prev_folder:
            return

        folder = await _db.get_doc("FileFolder", self.folder)
        if folder is None:
            throw(_("Folder “%(folder)s” not found") % {"folder": self.folder})
        await require_folder_write(folder)
        prev_space = (
            await _db.get_value("FileFolder", self._prev_folder, "space_user")
            if self._prev_folder
            else None
        )
        if folder["space_user"] != prev_space:
            await quota.ensure_room(folder["space_user"], self.file_size or 0)

    async def _check_attach(self) -> None:
        """Binding a file to a document takes write access to that document
        (:func:`grunt.storage.attachments.require_attach_access`) - however
        the binding comes: an upload, the files API, a script. Its readers
        open the file, so a stranger mustn't be able to slip one in. A pending
        upload (no id yet) is bound by the save that claims it.

        Unbinding (clearing ``attached_to_*`` or moving the file to another
        document) is :func:`detach`'s rule: write access to the document it
        leaves, and not while a field of it links the file - its uploader
        alone can't pull it out. A document already deleted holds nothing."""
        before = self.doc_before_save or {}
        old = (before.get("attached_to_doctype"), before.get("attached_to_id"))
        new = (self.attached_to_doctype, self.attached_to_id)
        if old == new:
            return
        if self.id and old[0] and old[1] and await _db.exists(old[0], old[1]):
            await _require_detach(str(self.id), old[0], old[1])
        if new[0] and new[1]:
            await require_attach_access(new[0], new[1])

    async def _keep_private(self) -> None:
        """A file of a DocType with ``force_private_attachments`` stays private.

        A new one is stored private whatever the upload asked for (as in
        Frappe), and so is a public one moved onto such a document (as
        :func:`grunt.storage.references.claim_referenced_files` does); turning
        a private one public is refused - saying nothing there would leave the
        user thinking it worked. A file that was already the document's and
        public before the DocType got the flag is left as it is: the flag
        guards new files, it doesn't sweep old ones."""
        if not self.is_public or not self.attached_to_doctype:
            return
        meta = await doctype_registry.get_meta(self.attached_to_doctype)
        if meta is None or not meta.force_private_attachments:
            return
        before = self.doc_before_save
        if before is not None and not before.get("is_public"):
            throw(
                _("Files of %(doctype)s are always private")
                % {"doctype": _(meta.label or meta.name)},
                "VALIDATION_ERROR",
            )
        if (
            before is not None
            and before.get("attached_to_doctype") == self.attached_to_doctype
            and before.get("attached_to_id") == self.attached_to_id
        ):
            return
        self.is_public = False

    async def before_delete(self) -> None:
        """A file that a document still uses can't be deleted.

        Used means attached to an existing document or linked from any
        document's field (an image in an article's text, a cover, ...):
        deleting it would break that document. Approved by the site owner
        (maks4a@gmail.com), 2026-10-13."""
        if (
            self.attached_to_doctype
            and self.attached_to_id
            and await _db.exists(self.attached_to_doctype, self.attached_to_id)
        ):
            throw(
                _("The file can't be deleted: it is attached to %(doctype)s “%(doc)s”")
                % {"doctype": self.attached_to_doctype, "doc": self.attached_to_id}
            )
        if used_in := await _documents_using(str(self.id)):
            throw(
                _("The file can't be deleted: it is used in %(doctype)s “%(doc)s”")
                % {"doctype": used_in[0], "doc": used_in[1]}
            )


# Fields that may hold a file's URL: file fields and free text / markup.
_REF_FIELD_TYPES = frozenset({"Attach", "Image", "RichText", "LongText", "Code", "JSON", "Data"})
# History and logs only remember a link - they don't keep a file in use.
_NOT_USERS = frozenset(
    {
        "File",
        "DocVersion",
        "DeletedDocument",
        "ActivityLog",
        "ViewLog",
        "AssignmentLog",
        "ErrorLog",
        "EmailQueue",
        "NotificationLog",
        "ScheduledJobLog",
        "WebhookLog",
        "IncomingWebhookLog",
    }
)


async def _documents_using(file_id: str) -> tuple[str, str] | None:
    """(DocType, id) of some document whose field links *file_id*, or ``None``.

    A child-table row is reported as its parent document.
    """

    session = require_session()
    pattern = f"%file_id={file_id}%"
    for dt in await doctype_registry.list_all():
        if dt.name in _NOT_USERS or not dt.has_table:
            continue
        meta = Meta(dt)
        table = meta.table
        columns = [
            table.c[f.fieldname]
            for f in meta.fields
            if f.fieldtype in _REF_FIELD_TYPES and f.fieldname in table.c
        ]
        if not columns:
            continue
        child = bool(dt.is_child)
        extra = [table.c.parent_doctype, table.c.parent_name] if child else []
        rows = await session.execute(
            select(table.c.name, *extra, *columns).where(
                or_(*(cast(c, String).like(pattern) for c in columns))
            )
        )
        for row in rows:
            values = row[1 + len(extra) :]
            # LIKE also matches a longer id that starts with this one.
            if not any(file_id in file_ids_in(str(v)) for v in values if v is not None):
                continue
            return (str(row[1]), str(row[2])) if child else (dt.name, str(row[0]))
    return None


@whitelist(method="POST")
async def upload(
    file: UploadFile,
    attached_to_doctype: str | None = None,
    attached_to_id: str | None = None,
    is_public: bool | None = None,
    folder: str | None = None,
    auto_folder: bool = False,
) -> dict[str, Any]:
    """Whitelisted method: Upload a file and create a File document.

    A file is private - readable via a signed URL (see
    :mod:`grunt.storage.signing`) by whoever may read it - unless ``is_public``
    is passed explicitly or the attachment's DocType sets
    ``public_attachments``. ``folder`` files it into a personal space
    (FileFolder) - that needs write access to the folder and room in its quota.
    ``auto_folder`` (a quick upload to a document) files it into
    *My files / Attachments / <DocType> / <document>* instead
    (:mod:`grunt.storage.attachments`). Attaching to a saved document
    (``attached_to_id``) takes write access to it.
    """
    if is_public is None:
        is_public = await _public_by_default(attached_to_doctype)
    if not file.filename:
        raise HTTPException(400, _("No filename provided"))
    # Fail before streaming the body; File.before_save checks again.
    folder = await _target_folder(attached_to_doctype, attached_to_id, folder, auto_folder)
    if folder and not auto_folder:
        row = await _db.get_doc("FileFolder", folder)
        if row is None:
            raise HTTPException(404, _("Folder “%(folder)s” not found") % {"folder": folder})
        await require_folder_write(row)

    content_type = file.content_type or "application/octet-stream"
    try:
        await files.validate_file_type(content_type, file.filename)
        # Streamed to disk while hashing - never held in memory whole.
        key, size = await get_storage_backend().put(file.file, max_bytes=files.upload_limit())
    except FileTooLargeError:
        from grunt.config import settings

        raise HTTPException(
            413,
            _("The file is too large (max %(size)s MB)") % {"size": settings.max_upload_size_mb},
        ) from None
    except ValueError as exc:
        raise HTTPException(415, str(exc)) from exc
    finally:
        await file.close()
    blob = await files.compress_stored(key, size, file.filename, content_type)

    # The blob is stored once whatever happens; this only decides whether a
    # re-upload of the same name + bytes by the same user for the same target
    # reuses its File row instead of listing a second one. A different name -
    # or the same bytes for a *different* document - gets its own row.
    same = await File.get_list(
        filters={
            "file_name": blob.filename,
            "content_hash": blob.key,
            "uploaded_by": user_id(),
            "attached_to_doctype": attached_to_doctype or None,
            "attached_to_id": attached_to_id or None,
            "folder": folder or None,
        },
        limit=1,
    )
    if same:
        return _upload_payload(same[0].as_dict(), deduped=True)

    doc = await files.create_file(
        blob.key,
        blob.size,
        blob.filename,
        blob.content_type,
        attached_to_doctype=attached_to_doctype,
        attached_to_id=attached_to_id,
        folder=folder,
        is_public=is_public,
        original_size=blob.original_size,
    )
    return _upload_payload(doc, deduped=False)


@whitelist(method="POST")
async def upload_from_url(
    url: str,
    folder: str | None = None,
    attached_to_doctype: str | None = None,
    attached_to_id: str | None = None,
    auto_folder: bool = False,
) -> dict[str, Any]:
    """Whitelisted method: download a file from the internet into *folder*
    (see :mod:`grunt.storage.remote` for what links are allowed) - or, as
    :func:`upload`, attach it to a document (``auto_folder`` - a quick upload)."""

    folder = await _target_folder(attached_to_doctype, attached_to_id, folder, auto_folder)
    if folder and not auto_folder:
        row = await _db.get_doc("FileFolder", folder)
        if row is None:
            raise HTTPException(404, _("Folder “%(folder)s” not found") % {"folder": folder})
        await require_folder_write(row)
    try:
        doc = await fetch_file(
            url.strip(),
            folder=folder or None,
            attached_to_doctype=attached_to_doctype,
            attached_to_id=attached_to_id,
            is_public=await _public_by_default(attached_to_doctype),
        )
    except RemoteFileError as exc:
        raise HTTPException(422, str(exc)) from exc
    except httpx2.HTTPError as exc:
        raise HTTPException(
            422, _("Could not download the file: %(error)s") % {"error": exc}
        ) from exc
    return _upload_payload(doc, deduped=False)


async def _public_by_default(doctype: str | None) -> bool:
    """Whether a new file of *doctype* is public: ``public_attachments``."""
    meta = await doctype_registry.get_meta(doctype) if doctype else None
    return bool(meta and meta.public_attachments)


async def _target_folder(
    doctype: str | None, doc_id: str | None, folder: str | None, auto: bool
) -> str | None:
    """Where an upload goes; refuses an attachment the user may not make."""
    if doc_id and not doctype:
        raise HTTPException(400, _("attached_to_id needs attached_to_doctype"))
    if doctype and doc_id:
        await require_attach_access(doctype, doc_id)
    if not auto:
        return folder
    if not doctype:
        raise HTTPException(400, _("A quick upload needs the document's DocType"))
    return await attachments_folder(doctype, doc_id)


def _upload_payload(doc: dict[str, Any], *, deduped: bool) -> dict[str, Any]:
    """Response shape shared by a fresh upload and a de-duplicated hit."""
    return {
        "id": str(doc["name"]),
        "url": doc["file_url"],
        "filename": doc["file_name"],
        "content_type": doc["content_type"],
        "size_bytes": doc["file_size"],
        "thumbnail_url": doc.get("thumbnail_url"),
        "folder": doc.get("folder"),
        "deduped": deduped,
    }


async def generate_missing_thumbnails(limit: int = 500, progress: Any = None) -> int:
    """Backfill previews for files that have none (made before, or on a failure).

    *progress* (a ``grunt.progress.Progress``) counts the files looked at; when
    *limit* stops the run early, the total shrinks to what was looked at.
    """
    rows = await _db.get_all(
        "File",
        filters={"thumbnail_url__isnull": True},
        fields=["name", "content_hash", "content_type"],
        limit=None,
    )
    rows = [row for row in rows if row.content_hash and can_thumbnail(row.content_type)]
    if progress:
        progress.set(stage=_("Creating thumbnails"), total=len(rows))
    made = 0
    for row in rows:
        if made >= limit:
            break
        if progress:
            progress.advance(1)
        key, ctype = row.content_hash, row.content_type
        if not key or not can_thumbnail(ctype) or not await files.ensure_thumbnail(key, ctype):
            continue
        url = files.thumbnail_url(str(row.name), key, ctype)
        await _db.set_value("File", row.name, {"thumbnail_url": url})
        made += 1
    if progress:
        progress.set(total=progress.done)  # the limit stopped it: what was looked at
    return made


# Types a browser shows itself without running the file's own scripts - never
# HTML or SVG, which would execute on our origin.
INLINE_TYPES = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "text/plain"}
)


@whitelist(method="GET", allow_guest=True)
async def get_content(
    file_id: str,
    exp: int | None = None,
    sig: str | None = None,
    thumb: bool = False,
    w: int | None = None,
    inline: bool = False,
    request: Request | None = None,
) -> Response:
    """Whitelisted method: Stream file content from storage (``thumb`` - its preview,
    ``w`` - a preview that wide, one of ``WEB_WIDTHS``, for ``srcset`` on pages,
    ``inline`` - open in the browser instead of downloading, for ``INLINE_TYPES``).

    A private file needs either a valid signature (``exp`` + ``sig``, appended
    to every file URL the API hands out) or a user allowed to read it.
    """
    # Use grunt.db directly to avoid permission checks that require an active user.
    doc = await _db.get_value(
        "File",
        file_id,
        [
            "name",
            "owner",
            "content_hash",
            "content_type",
            "file_name",
            "is_public",
            "attached_to_doctype",
            "attached_to_id",
        ],
        as_dict=True,
    )
    if not doc:
        raise HTTPException(404, _("File not found"))

    # A private file needs an authenticated user who may read it - which, for
    # an attachment, means reading the document it is attached to.
    if not doc.is_public and not verify(file_id, exp, sig):
        user = session_user()
        if user is None:
            raise HTTPException(401, _("Authentication required to access this file"))

        meta = await doctype_registry.get_meta("File")
        if meta is None or not await permission_checker.check(meta, "read", doc, user=user):
            raise HTTPException(403, _("No access to the file"))

    key = doc.content_hash or ""
    storage = get_storage_backend()
    # A sized preview for a page's srcset, made on first request. A width
    # outside WEB_WIDTHS or a file without previews (SVG) gets the original.
    width = None
    if w in WEB_WIDTHS and await files.ensure_thumbnail(key, doc.content_type, w):
        width, thumb = (None if w == THUMB_WIDTH else w), True
    # A blob never changes (it is named by its hash) - let the browser keep
    # it and revalidate by ETag. A public file (website images) may sit in a
    # shared cache (CDN); anything else is per user.
    etag = f'"{key}-{width or "thumb"}"' if thumb else f'"{key}"'
    scope = "public" if doc.is_public else "private"
    headers = {"ETag": etag, "Cache-Control": f"{scope}, max-age=86400"}
    if isinstance(request, Request) and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    try:
        # The original may be in cloud storage - fetched into the local cache.
        path = storage.thumbnail_path(key, width) if thumb else await blob_path(key)
    except FileNotFoundError:
        path = None
    if path is None or not path.exists():
        raise HTTPException(404, _("File not found on storage"))
    if thumb:
        return FileResponse(path, media_type=THUMB_MIMETYPE, headers=headers)
    shown = inline and doc.content_type in INLINE_TYPES
    if shown:
        # A PDF previewed in an <iframe> of the site's own pages (RichText file embed).
        headers["X-Frame-Options"] = "SAMEORIGIN"
    # Streamed from disk, with Range support (video, large PDFs).
    return FileResponse(
        path,
        media_type=doc.content_type,
        filename=doc.file_name or "file",
        content_disposition_type="inline" if shown else "attachment",
        headers=headers,
    )


async def public_file(filename: str, request: Request | None = None) -> Response:
    """A public file by a path that ends in its extension: ``<file id>.<ext>``.

    For viewers that pick the format from the URL - Office for the web
    (``view.officeapps.live.com``) fetches the file anonymously and needs the
    ``.docx`` / ``.xlsx`` at the end - and for PDFs shown in an <iframe> on the
    site (RichText file embed). Only ``is_public`` files (published website
    content); anything else is a 404, signed or not. The extension must be
    the file's own, so one id has one address.
    """
    fid, _dot, ext = filename.partition(".")
    doc = await _db.get_value(
        "File", fid, ["content_hash", "content_type", "file_name", "is_public"], as_dict=True
    )
    name = (doc or {}).get("file_name") or ""
    if (
        not doc
        or not doc.is_public
        or not ext
        or "." not in name
        or name.rsplit(".", 1)[1].lower() != ext.lower()
    ):
        raise HTTPException(404, _("File not found"))
    key = doc.content_hash or ""
    etag = f'"{key}"'
    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=86400",
        "X-Frame-Options": "SAMEORIGIN",
    }
    if isinstance(request, Request) and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    try:
        path = await blob_path(key)
    except FileNotFoundError:
        path = None
    if path is None or not path.exists():
        raise HTTPException(404, _("File not found on storage"))
    return FileResponse(
        path,
        media_type=doc.content_type,
        filename=name,
        content_disposition_type=("inline" if doc.content_type in INLINE_TYPES else "attachment"),
        headers=headers,
    )


@whitelist(method="GET")
async def get_list(
    filters: dict[str, Any] | None = None,
    search: str = "",
    limit: int = 50,
    page: int = 1,
    order_by: str = "created_at",
    order: str = "desc",
) -> dict[str, Any]:
    """Whitelisted method: List files.

    ``search`` does a case-insensitive substring match on the file name;
    ``filters`` is a raw operator-aware filter dict (e.g.
    ``{"content_type__in": [...], "attached_to_doctype": "..."}``).
    """
    all_filters = dict(filters or {})
    if search.strip():
        all_filters["file_name__ilike"] = search.strip()
    records = await File.get_list(
        filters=all_filters or None, order_by=order_by, order=order, limit=limit, page=page
    )
    # ``records`` is row-level filtered, so the total must be too - a raw count
    # would reveal how many files the user may NOT see.
    total = await documents.count("File", filters=all_filters or None, respect_permissions=True)

    return {
        "items": [
            {
                "name": str(r.name),
                "url": r.file_url,
                "thumbnail_url": r.thumbnail_url,
                "filename": r.file_name,
                "content_type": r.content_type,
                "content_hash": r.content_hash,
                "size_bytes": r.file_size,
                "created_at": str(r.created_at) if r.created_at else None,
                "uploaded_by": r.uploaded_by,
                "attached_to_doctype": r.attached_to_doctype,
                "attached_to_id": r.attached_to_id,
            }
            for r in records
        ],
        "total": total,
    }


@whitelist(method="DELETE")
async def remove(file_id: str) -> bool:
    """Whitelisted method: Delete a file (permission-checked by delete_doc).

    The blob stays until the storage garbage collector finds nothing - no
    other File row, no trashed snapshot - pointing at it (grunt.storage.gc).
    """
    await documents.delete_doc("File", file_id)
    return True


@whitelist(method="GET")
async def get_document_files(doctype: str, doc_id: str) -> dict[str, Any]:
    """Whitelisted method: the files attached to a document (the form's «Files»
    dialog) - for whoever may read it.

    ``in_field`` - a field of the document links the file (it goes when the
    field is cleared, not by detaching); ``can_attach`` - the user may add
    and detach files (write access to the document).
    """
    # Also the permission check; with child rows - their fields may link files too.
    doc = await documents.get_doc(doctype, doc_id)
    meta = await doctype_registry.get_meta(doctype)
    can_attach = meta is not None and await permission_checker.check(meta, "write", doc)
    in_fields = await referenced_file_ids(doctype, dict(doc))
    rows = await _db.get_all(
        "File",
        filters={"attached_to_doctype": doctype, "attached_to_id": doc_id},
        fields=[
            "name",
            "file_name",
            "file_url",
            "thumbnail_url",
            "content_type",
            "file_size",
            "uploaded_by",
            "created_at",
        ],
        order_by="created_at",
        order="asc",
        limit=None,
    )
    emails = sorted({r.uploaded_by for r in rows if r.uploaded_by})
    names = {
        u.name: u.full_name or u.name
        for u in (await get_users_by_ids(emails, fields=["name", "full_name"]) if emails else [])
    }
    return {
        "items": [
            {
                "name": str(r.name),
                "url": r.file_url,
                "thumbnail_url": r.thumbnail_url,
                "filename": r.file_name,
                "content_type": r.content_type,
                "size_bytes": r.file_size,
                "uploaded_by": r.uploaded_by,
                "uploaded_by_name": names.get(r.uploaded_by) or r.uploaded_by,
                "created_at": str(r.created_at) if r.created_at else None,
                "in_field": str(r.name) in in_fields,
            }
            for r in rows
        ],
        "can_attach": can_attach,
    }


@whitelist(method="POST")
async def detach(file_id: str) -> bool:
    """Whitelisted method: the file stops being its document's - for whoever
    may write the document (not only who uploaded it).

    The file stays where it is filed (its uploader's folder), where it can be
    deleted; one a field of the document links is refused - clearing the
    field releases it (:func:`grunt.storage.references.release_dropped_files`).
    """
    row = await _db.get_value(
        "File", file_id, ["name", "attached_to_doctype", "attached_to_id"], as_dict=True
    )
    if not row or not row.attached_to_doctype or not row.attached_to_id:
        throw(_("The file is not attached to a document"), "NOT_FOUND")
    await _require_detach(file_id, row.attached_to_doctype, row.attached_to_id)
    await _db.set_value("File", file_id, {"attached_to_doctype": None, "attached_to_id": None})
    return True


async def _require_detach(file_id: str, doctype: str, doc_id: str) -> None:
    """The file may leave document *doctype* / *doc_id*: the user may write
    it, and none of its fields - child rows included - links the file."""
    await require_attach_access(doctype, doc_id)
    # With its child rows (no ``expand=[]``): an Attach field may sit in a table.
    doc = await documents.get_doc(doctype, doc_id, ignore_permissions=True)
    if file_id in await referenced_file_ids(doctype, dict(doc)):
        throw(
            _("The file is in a field of the document: clear the field instead"),
            "VALIDATION_ERROR",
        )


@whitelist(method="POST")
async def attach(file_id: str, doctype: str, doc_id: str) -> bool:
    """Whitelisted method: attach one of the user's own library files - one
    attached to no document - to a document they may write («From my files»
    in the form's «Files» dialog). It stays in its folder.

    A document with ``force_private_attachments`` makes it private, as a
    save that claims a library file does (grunt.storage.references)."""
    row = await _db.get_value(
        "File",
        file_id,
        ["name", "uploaded_by", "is_public", "attached_to_doctype", "attached_to_id"],
        as_dict=True,
    )
    if not row or row.uploaded_by != user_id():
        throw(_("Only your own files can be attached"), "PERMISSION_DENIED")
    if row.attached_to_doctype == doctype and row.attached_to_id == doc_id:
        return True
    if row.attached_to_id:
        throw(_("The file already belongs to another document"), "VALIDATION_ERROR")
    await require_attach_access(doctype, doc_id)
    values: dict[str, Any] = {"attached_to_doctype": doctype, "attached_to_id": doc_id}
    meta = await doctype_registry.get_meta(doctype)
    if row.is_public and meta is not None and meta.force_private_attachments:
        values["is_public"] = False
    await _db.set_value("File", file_id, values)
    return True
