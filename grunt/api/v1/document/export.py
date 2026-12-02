"""Export and Print RPC methods (``/api/v1/method/...``).

RPC: grunt.api.v1.document.export.export_csv - CSV export (list view)
RPC: grunt.api.v1.document.export.print - single doc as html/pdf/xlsx/docx
RPC: grunt.api.v1.document.export.preview - render an ad-hoc Jinja2 template
RPC: grunt.api.v1.document.export.export_file - bulk export via io registry (any registered format)
"""

import csv as csv_module
import io
from datetime import datetime
from html import escape as html_escape
from typing import Any

from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse
lazy from jinja2 import TemplateError

from grunt.api.context import whitelist
from grunt.auth.user_display import name_user_columns, user_columns
from grunt.i18n import _
from grunt.io.exporters.registry import ListExportContext, get_exporter, get_exporters
from grunt.local import require_session, user_id
from grunt.log import log
from grunt.permissions.access_log import record_access
from grunt.permissions.guards import doctype_guard
from grunt.permissions.rbac import permission_checker
lazy from grunt.api.v1.docs.utils import _generate_xlsx_single, _non_layout_fields, default_sort
lazy from grunt.document.api import documents
lazy from grunt.print.pdf import PdfEngineError, html_to_pdf
lazy from grunt.print.renderer import (
    apply_letter_head,
    get_print_format_template,
    load_letter_head,
    render_docx,
    render_from_string,
    render_letter_head,
    render_print_html,
)
lazy from grunt.storage.signing import sign_authorized_file_urls

_AUTOPRINT_SCRIPT = (
    "<script>"
    "window.onload=function(){"
    "window.print();"
    "window.onafterprint=function(){window.close();};"
    "};"
    "</script>"
)


async def _export_via_registry(
    doctype: str,
    fmt: str,
    filters: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    search: str | None = None,
    sort_by: str | None = None,
    sort_order: str | None = None,
    group_by: str | None = None,
    filter_summary: str | None = None,
) -> Response:

    exporter = get_exporter(fmt)
    if exporter is None:
        available = [e.id for e in get_exporters()]
        raise HTTPException(
            status_code=400,
            detail=_("Unknown format “%(format)s”. Available: %(available)s")
            % {"format": fmt, "available": ", ".join(available)},
        )

    dt = await doctype_guard(doctype, "export")
    fields = all_fields = _non_layout_fields(dt.doc)
    if columns:
        by_name = {f.fieldname: f for f in fields}
        fields = [by_name[c] for c in columns if c in by_name] or fields
    field_names = [f.fieldname for f in fields]
    if group_by and group_by not in field_names:
        field_names.append(group_by)

    # Grouped lists are ordered by the group field, like the list view.
    order_by, order = (
        (group_by, "asc") if group_by else await default_sort(doctype, sort_by, sort_order)
    )
    rows = await documents.get_list(
        doctype,
        limit=10_000,
        filters=filters if filters else None,
        fields=field_names,
        order_by=order_by,
        order=order,
        search=search,
    )

    # People by name, not by id (#357, Q4).
    # The grouping column may not be among the exported ones. Rows are grouped
    # on the id, the name is only the label - namesakes are two groups.
    user_cols = user_columns(all_fields, field_names)
    group_key = None
    if group_by in user_cols:
        group_key = "__group_key"
        for row in rows:
            row[group_key] = row.get(group_by)
    await name_user_columns(rows, user_cols)

    ctx = ListExportContext(
        total=rows.meta.get("total") or len(rows),
        group_by=group_by,
        group_key=group_key,
        filter_summary=filter_summary,
    )
    content = await exporter.export_list(doctype, rows, fields, ctx)
    filename = exporter.filename(doctype)
    await record_access(
        "Export", doctype, file_format=fmt, rows=len(rows), filters=_asked(filters, search)
    )

    return Response(
        content=content,
        media_type=exporter.content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@whitelist()
async def export_csv(
    doctype: str,
    sort_by: str = "modified_at",
    sort_order: str = "desc",
    filters: dict[str, Any] | None = None,
    search: str | None = None,
    fields: str | None = None,
) -> StreamingResponse:
    """Export documents as CSV."""

    dt = await doctype_guard(doctype, "export")
    parsed_fields = fields.split(",") if fields else ["*"]

    data = await documents.get_list(
        doctype,
        limit=1000,
        order_by=sort_by,
        order=sort_order,
        filters=filters if filters else None,
        search=search,
        fields=parsed_fields,
    )

    output = io.StringIO()
    if data:
        await name_user_columns(data, user_columns(dt.doc.fields, data[0].keys()))
        writer = csv_module.DictWriter(output, fieldnames=data[0].keys())
        writer.writeheader()
        writer.writerows(data)

    output.seek(0)
    await record_access(
        "Export", doctype, file_format="csv", rows=len(data), filters=_asked(filters, search)
    )

    filename = f"{doctype}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@whitelist()
async def print(
    doctype: str,
    doc_id: str,
    fmt: str = "html",  # html | pdf | xlsx | docx
    print_format: str | None = None,
    autoprint: bool = False,
    token: str | None = None,  # unused: absorbs ?token= consumed by auth, not by us
) -> Response:
    """Generate document in requested format: html, pdf, xlsx, or docx."""

    doc = await documents.get_doc(doctype, doc_id)
    dt = await doctype_guard(doctype, "print")
    await permission_checker.require(dt, "print", doc)
    session = require_session()

    if fmt == "xlsx":
        content = _generate_xlsx_single(dt.doc, doc)
        await record_access("Print", doctype, doc_id=doc_id, file_format=fmt)
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{doctype}_{doc_id[:8]}.xlsx"'},
        )

    if fmt == "docx":
        pf = await get_print_format_template(session, doctype, print_format)
        if pf and pf[1] == "docx":
            try:
                docx_bytes = render_docx(pf[0], doc)
                await record_access("Print", doctype, doc_id=doc_id, file_format=fmt)
                return Response(
                    content=docx_bytes,
                    media_type=(
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    ),
                    headers={
                        "Content-Disposition": (
                            f'attachment; filename="{doctype}_{doc_id[:8]}.docx"'
                        )
                    },
                )
            except Exception as e:
                raise HTTPException(
                    status_code=500, detail=_("DOCX generation error: %(error)s") % {"error": e}
                ) from e
        raise HTTPException(
            status_code=404,
            detail=_("DOCX template not found. Create a PrintFormat with template_type='docx'."),
        )

    if fmt in ("pdf", "html"):
        # PrintFormat (or the standard template) + letterhead.
        html = await render_print_html(doctype, doc, print_format)

        html = await sign_authorized_file_urls(html, user_id())
        if fmt == "html":
            await record_access("Print", doctype, doc_id=doc_id, file_format=fmt)
            if autoprint:
                html = html.replace("</body>", f"{_AUTOPRINT_SCRIPT}</body>", 1)
            return Response(content=html, media_type="text/html")

        # PDF via headless Chromium (Playwright)

        try:
            pdf_bytes = await html_to_pdf(html)
        except PdfEngineError as err:
            raise HTTPException(status_code=501, detail=str(err)) from err
        await record_access("Print", doctype, doc_id=doc_id, file_format=fmt)

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{doctype}_{doc_id[:8]}.pdf"'},
        )

    raise HTTPException(
        status_code=400,
        detail=_("Unknown format: %(format)s. Supported: html, pdf, xlsx, docx") % {"format": fmt},
    )


def _template_error_html(message: str) -> str:
    title = _("Template error:")
    return f"<pre style='color:red;padding:1rem'>{title}\n{html_escape(message)}</pre>"


@whitelist()
async def preview(
    doctype: str,
    template: str,
    doc_id: str | None = None,
    letter_head: str | None = None,
    no_letter_head: bool = False,
) -> Response:
    """Render an arbitrary Jinja2 HTML template against a document (or sample).

    Like the real print, the letterhead (``letter_head`` or the default one)
    is added unless ``no_letter_head``.
    """

    template_str = (template or "").strip()
    if not template_str:
        raise HTTPException(422, detail=_("template is required"))

    dt = await doctype_guard(doctype, "print")

    if doc_id:
        doc = await documents.get_doc(doctype, doc_id)
        await permission_checker.require(dt, "print", doc)
    else:
        # Use first available document as sample
        sample_list = await documents.get_list(doctype, limit=1)
        if sample_list:
            doc = sample_list[0]
        else:
            # Synthetic empty doc with all field names set to None
            doc: dict[str, str | None] = {f.fieldname: None for f in dt.fields}
            doc.setdefault("name", _("Sample"))

    lh = None if no_letter_head else await load_letter_head(letter_head or None)
    rendered_lh = render_letter_head(lh, doc) if lh else None
    try:
        html = render_from_string(
            template_str,
            doc,
            doctype_label=dt.label,
            fields=dt.fields,
            letter_head=rendered_lh,
        )
    except TemplateError as e:
        # The author's own template: its Jinja message (line, undefined name) is
        # what they need to fix it. Escaped - it may quote template text.
        html = _template_error_html(f"{type(e).__name__}: {e.message or ''}")
    except Exception as e:
        log.exception("print.preview_failed", doctype=doctype)
        html = _template_error_html(
            _("{error} - details are in the server log.").format(error=type(e).__name__)
        )
    else:
        if rendered_lh and "letter_head" not in template_str:
            html = apply_letter_head(html, rendered_lh)

    signed = await sign_authorized_file_urls(html, user_id())
    return Response(content=signed, media_type="text/html")


@whitelist()
async def export_file(
    doctype: str,
    fmt: str = "xlsx",
    filters: dict[str, Any] | None = None,
    # Plain `str` so the dispatcher keeps them raw (a numeric search stays a string).
    fields: str = "",
    search: str = "",
    sort_by: str = "",
    sort_order: str = "",
    group_by: str = "",
    filter_summary: str = "",
    token: str | None = None,  # unused: absorbs ?token= consumed by auth, not by us
) -> Response:
    """Bulk-export all documents (up to 10 000) for a DocType via the io registry.

    The optional params mirror the list view: ``fields`` - visible columns
    in order (comma-separated), ``search`` / ``sort_*``, ``group_by`` and the
    filters as display text for the export's header.
    """
    return await _export_via_registry(
        doctype,
        fmt=fmt,
        filters=filters,
        columns=[c.strip() for c in fields.split(",") if c.strip()],
        search=search or None,
        sort_by=sort_by or None,
        sort_order=sort_order or None,
        group_by=group_by or None,
        filter_summary=filter_summary or None,
    )


def _asked(filters: Any, search: str | None) -> dict[str, Any] | None:
    """What an export asked for - the filters and the search text, if any."""
    asked = {k: v for k, v in (("filters", filters), ("search", search)) if v}
    return asked or None
