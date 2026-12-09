"""Data Import / Export whitelisted methods."""

import base64
import json
from typing import Any, cast

from grunt.api.context import whitelist
from grunt.data_import.tasks import run_data_import
from grunt.errors import throw
from grunt.i18n import _
from grunt.permissions.access_log import record_access
from grunt.permissions.guards import doctype_guard, write_guard
from grunt.tasks.enqueue import enqueue
lazy from grunt.document.api import documents
lazy from grunt.io.doctypes.DataImport.data_import import DataImport


@whitelist(method="GET")
async def get_import_preview(data_import_id: str) -> dict[str, Any]:
    """Return column headers, preview rows, and auto-suggested field mapping."""

    di_doc = cast("DataImport", await documents.get_doc_instance("DataImport", data_import_id))
    return await di_doc.get_import_preview()


@whitelist(method="POST")
async def check_values(data_import_id: str, mapping: str | dict | None = None) -> dict[str, Any]:
    """Cells the import can't convert (for the value mapping) and mapping warnings.

    *mapping* - the column mapping being edited, as JSON (default: the saved one).
    """
    di_doc = cast("DataImport", await documents.get_doc_instance("DataImport", data_import_id))
    parsed = json.loads(mapping) if isinstance(mapping, str) and mapping else mapping
    return await di_doc.check_values(parsed if isinstance(parsed, dict) else None)


@whitelist(method="POST")
async def refresh_google_sheet(data_import_id: str) -> dict[str, Any]:
    """Download the import's Google Sheet again into a new file."""
    await write_guard("DataImport", "write")
    di_doc = cast("DataImport", await documents.get_doc_instance("DataImport", data_import_id))
    await doctype_guard(di_doc.doctype_name, "import")
    if not di_doc.google_sheets_url:
        throw(_("No Google Sheets link"), "VALIDATION")
    di_doc.file = None
    await di_doc.save()
    return {"file": di_doc.file}


@whitelist(method="GET")
async def download_failed_rows(data_import_id: str) -> dict[str, Any]:
    """The rows the import skipped as XLSX (base64): the file's columns + the error."""
    di_doc = cast("DataImport", await documents.get_doc_instance("DataImport", data_import_id))
    await doctype_guard(di_doc.doctype_name, "import")
    file_bytes, filename = await di_doc.failed_rows_xlsx()
    return {
        "filename": filename,
        "content": base64.b64encode(file_bytes).decode("utf-8"),
        "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }


@whitelist(method="GET")
async def get_import_status(data_import_id: str) -> dict[str, Any]:
    """Return the current status and progress of a DataImport record."""
    doc = await DataImport.find_doc(data_import_id)
    if not doc:
        throw(_("DataImport not found"), "NOT_FOUND")
    return {
        "name": doc.name,
        "status": doc.status,
        "total_rows": doc.total_rows or 0,
        "processed_rows": doc.processed_rows or 0,
        "error_count": doc.error_count or 0,
        "error_log": doc.error_log or [],
    }


@whitelist(method="POST")
async def run_import_job(data_import_id: str) -> dict[str, Any]:
    """Start an import job via the background task queue.

    The queued task runs as SYSTEM_USER (it must - the import itself writes
    into whatever target doctype the DataImport record names, which the
    triggering user may have no access to). That makes this check load-
    bearing in a way `get_import_preview`/`get_import_status` aren't: without
    it, any authenticated user who obtains a DataImport id (log line, shared
    link, id guessing) could trigger someone else's privileged bulk-write -
    DataImport is create/write/delete-restricted to "System Manager" for
    exactly this reason, but nothing enforced that restriction on the one
    action that actually executes the write.
    """

    await write_guard("DataImport", "write")
    di = await DataImport.find_doc(data_import_id)
    if not di:
        throw(_("DataImport not found"), "NOT_FOUND")
    # The task writes as SYSTEM_USER - whoever starts it needs `import` themselves.
    await doctype_guard(di.doctype_name, "import")
    file = str(di.file or "")
    await record_access(
        "Import",
        di.doctype_name,
        file_format=file.rsplit(".", 1)[-1] if "." in file else None,
        filters={
            "data_import": data_import_id,
            "import_type": di.import_type,
            "dry_run": bool(di.dry_run),
        },
    )

    # After the commit, so the worker reads the import as saved. Without Redis
    # the in-memory broker runs it in this process - in the background either way.
    enqueue(run_data_import, data_import_id)

    return {"name": data_import_id, "message": "Import started in background"}


@whitelist(method="GET")
async def download_template(doctype: str, fmt: str = "csv") -> dict[str, Any]:
    """Return template data (base64) and filename."""

    await doctype_guard(doctype, "import")

    try:
        file_bytes, filename = await DataImport.download_template(doctype, fmt=fmt)
        return {
            "filename": filename,
            "content": base64.b64encode(file_bytes).decode("utf-8"),
            "mime_type": "text/csv"
            if fmt == "csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
    except KeyError:
        throw(_("DocType “%(doctype)s” not found") % {"doctype": doctype}, "NOT_FOUND")


@whitelist(method="GET")
async def export_quick(
    doctype: str,
    fmt: str = "csv",
    fields: str | None = None,
    filters: str | None = None,
    limit: int = 10000,
) -> dict[str, Any]:
    """Quick one-shot export returning base64 content."""

    await doctype_guard(doctype, "export")
    parsed_filters = json.loads(filters) if filters else None
    parsed_fields = [f.strip() for f in fields.split(",")] if fields else None

    try:
        file_bytes, filename = await DataImport.export_doctype(
            doctype,
            filters=parsed_filters,
            fields=parsed_fields,
            fmt=fmt,
            limit=int(limit),
        )
        await record_access("Export", doctype, file_format=fmt, filters=parsed_filters)
        return {
            "filename": filename,
            "content": base64.b64encode(file_bytes).decode("utf-8"),
            "mime_type": "text/csv"
            if fmt == "csv"
            else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }
    except Exception as e:
        throw(str(e))
