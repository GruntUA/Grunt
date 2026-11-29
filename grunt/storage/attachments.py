"""A document's files: who may attach them, where a quick upload is filed.

**Attaching.** A file becomes a document's (``File.attached_to_*``) only for
someone who may change that document - :func:`require_attach_access`, checked
by ``File.before_save`` whenever the target changes. Reading the document is
what lets people open its private files (``File.access_from``), so letting
anyone attach would let a stranger slip files into a document they can't even
see. A *pending* upload (DocType set, no id yet: a form not saved) is bound
later by :func:`grunt.storage.references.claim_referenced_files`, when the
saving user has proved they may write.

**Quick upload** (``DocField.quick_upload``, the «Files» dialog of a form)
skips choosing a folder: the file goes into the uploader's own space::

    My files / Attachments / <DocType label> / <document title>

:func:`attachments_folder` finds the DocType and document folders by
``FileFolder.reference_doctype`` / ``reference_id`` - not by name, so renaming
or moving them doesn't make a second one appear. An upload for a document not
saved yet lands in the DocType folder and moves into the document's when the
save claims it (:func:`file_claimed_uploads`).
"""

from typing import Any

from grunt.auth.current import acting_user
from grunt.db.api import GruntDB
from grunt.errors import throw
from grunt.i18n import _
from grunt.metadata.registry import doctype_registry
lazy from grunt.document.api import documents
lazy from grunt.permissions.rbac import permission_checker
lazy from grunt.storage.doctypes.FileFolder.file_folder import get_home_folder

_db = GruntDB()  # stateless: reads through the context's session

# Longest folder name made from a document's title.
_TITLE_MAX = 80


async def require_attach_access(doctype: str, doc_id: str) -> dict[str, Any]:
    """The document *doctype* / *doc_id* if the current user may attach files
    to it (write access); otherwise an error."""
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        throw(_("DocType “%(doctype)s” not found") % {"doctype": doctype}, "NOT_FOUND")
    row = await _db.get_doc(doctype, doc_id)
    if row is None:
        throw(
            _("%(doctype)s “%(doc)s” not found")
            % {"doctype": _(meta.label or meta.name), "doc": doc_id},
            "NOT_FOUND",
        )
    if not await permission_checker.check(meta, "write", row):
        throw(
            _("You can't attach files to %(doctype)s “%(doc)s”")
            % {"doctype": _(meta.label or meta.name), "doc": doc_id},
            "PERMISSION_DENIED",
        )
    return row


async def attachments_folder(doctype: str, doc_id: str | None = None) -> str:
    """The current user's folder for quick uploads to *doctype* (and its
    document *doc_id*), created on first use; its id."""
    user = acting_user().email
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        throw(_("DocType “%(doctype)s” not found") % {"doctype": doctype}, "NOT_FOUND")
    doctype_folder = await _find(user, doctype, None)
    if doctype_folder is None:
        root = await _root_folder()
        doctype_folder = await _create(_(meta.label or meta.name), root, reference_doctype=doctype)
    if not doc_id:
        return doctype_folder
    return await _document_folder(user, meta, doc_id, doctype_folder)


async def file_claimed_uploads(doctype: str, doc_id: str, ids: list[str], user: str) -> int:
    """Move *user*'s quick uploads among *ids* - waiting in the DocType folder
    while the document had no id - into the document's folder; how many."""
    doctype_folder = await _find(user, doctype, None)
    if doctype_folder is None:
        return 0
    waiting = await _db.get_all(
        "File",
        filters={
            "name__in": ids,
            "folder": doctype_folder,
            "uploaded_by": user,
            "attached_to_doctype": doctype,
            "attached_to_id": doc_id,
        },
        fields=["name"],
        limit=None,
    )
    if not waiting:
        return 0
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        return 0
    target = await _document_folder(user, meta, doc_id, doctype_folder)
    return await _db.bulk_update(
        "File", {"name__in": [str(r.name) for r in waiting]}, {"folder": target}
    )


async def _document_folder(user: str, meta: Any, doc_id: str, doctype_folder: str) -> str:
    found = await _find(user, meta.name, doc_id)
    if found is not None:
        return found
    title = await _title_of(meta, doc_id)
    name = title
    if title != doc_id and await _db.exists(
        "FileFolder", {"parent_folder": doctype_folder, "folder_name": title}
    ):
        name = f"{title} ({doc_id})"  # two documents with one title
    return await _create(name, doctype_folder, reference_doctype=meta.name, reference_id=doc_id)


async def _title_of(meta: Any, doc_id: str) -> str:
    """The document's title (its id when it has none), fit for a folder name."""
    title = ""
    if meta.title_field and meta.title_field != "name":
        title = str(await _db.get_value(meta.name, doc_id, meta.title_field) or "")
    title = " ".join(title.replace("/", " ").split())
    if len(title) > _TITLE_MAX:
        title = title[: _TITLE_MAX - 1].rstrip() + "…"
    return title or doc_id


async def _find(user: str, doctype: str, doc_id: str | None) -> str | None:
    """The user's folder bound to *doctype* (``doc_id`` None) or to that document."""
    name = await _db.get_value(
        "FileFolder",
        {
            "space_user": user,
            "reference_doctype": doctype,
            **({"reference_id": doc_id} if doc_id else {"reference_id__is": "not set"}),
        },
    )
    return str(name) if name else None


async def _root_folder() -> str:
    """«Attachments» in the user's home folder (by name: renamed - a new one)."""
    home = (await get_home_folder())["name"]
    label = _("Attachments")
    found = await _db.get_value(
        "FileFolder",
        {"parent_folder": home, "folder_name": label, "reference_doctype__is": "not set"},
    )
    return str(found) if found else await _create(label, home)


async def _create(name: str, parent: str, **reference: str) -> str:
    doc = await documents.new_doc(
        "FileFolder", {"folder_name": name, "parent_folder": parent, **reference}
    )
    return str(doc.name)
