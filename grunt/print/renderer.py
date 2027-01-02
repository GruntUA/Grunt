"""Print template renderer using Jinja2.

Supports:
- Standard template (auto-generated from DocType fields)
- Custom PrintFormat templates (stored in DB or files)
- Output formats: HTML, PDF (headless Chromium via Playwright), XLSX (openpyxl)
"""

import re
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from jinja2 import BaseLoader, Environment, FileSystemLoader, TemplateNotFound, select_autoescape
lazy from jinja2.sandbox import SandboxedEnvironment

from grunt.db.api import db
from grunt.i18n.jinja import install as install_i18n
from grunt.i18n.meta import translate_doctype_meta
from grunt.i18n.service import translation_service
from grunt.local import _session_ctx
from grunt.log import log
from grunt.metadata.registry import doctype_registry
from grunt.print.filters import JINJA_FILTERS
from grunt.print.layout import PrintField, PrintSection, build_print_layout, image_data_uri
from grunt.site.manager import site_manager
from grunt.utils.undefined import RowUndefined
lazy from grunt.auth.user_display import user_names
lazy from grunt.config import settings
lazy from grunt.contacts.links import linked_docs
lazy from grunt.geo.address_format import address_lines, lines_html
lazy from grunt.workflow.approvals import approval_rows

# Core templates directory
_CORE_TEMPLATE_DIR = Path(__file__).parent / "templates"


def _get_template_dirs() -> list[str]:
    """Collect all template directories from installed apps."""
    dirs: list[str] = []
    ext_apps_dir = site_manager.bench_dir / "apps"
    if ext_apps_dir.is_dir():
        for tpl_dir in ext_apps_dir.glob("*/*/templates"):
            dirs.append(str(tpl_dir))
    if _CORE_TEMPLATE_DIR.exists():
        dirs.append(str(_CORE_TEMPLATE_DIR))
    return dirs


def _get_jinja_env() -> Environment:
    """Create a Jinja2 environment with all template directories.

    Sandboxed: a PrintFormat template is stored in the DB and rendered with the
    document's data, so even though only a System Manager authors it, a plain
    Environment would let that template run arbitrary Python. SandboxedEnvironment
    blocks ``__``/private attribute traversal while leaving templating intact.
    """

    dirs = _get_template_dirs()
    env = SandboxedEnvironment(
        loader=FileSystemLoader(dirs) if dirs else BaseLoader(),
        autoescape=select_autoescape(["html"]),
        undefined=RowUndefined,
    )
    env.filters.update(JINJA_FILTERS)

    return install_i18n(env)


def render_template(template_name: str, doc: dict[str, Any]) -> str:
    """Render a named Jinja2 print template with document data."""
    env = _get_jinja_env()
    template = env.get_template(template_name)
    return template.render(doc=doc, now=datetime.now(UTC))


def render_standard(
    doctype_label: str,
    layout: list[PrintSection],
    doc: dict[str, Any],
    title: str | None = None,
    users: dict[str, str] | None = None,
) -> str:
    """Render the standard print template: *layout* from :func:`build_print_layout`.

    *users* - ``id -> full name`` (``owner`` in the footer)."""
    env = _get_jinja_env()
    try:
        template = env.get_template("standard.html")
    except TemplateNotFound:
        # Fallback: inline minimal template
        return _render_fallback(doctype_label, layout, doc)

    return template.render(
        doctype_label=doctype_label,
        title=title,
        layout=layout,
        doc=doc,
        users=users or {},
        lang=translation_service.get_lang(),
        now=datetime.now(UTC),
    )


def render_from_string(template_str: str, doc: dict[str, Any], **extra: Any) -> str:
    """Render a Jinja2 template from a raw string (for DB-stored PrintFormats)."""
    env = _get_jinja_env()
    template = env.from_string(template_str)
    return template.render(doc=doc, now=datetime.now(UTC), **extra)


async def get_print_format_template(
    session: Any,
    doctype: str,
    format_name: str | None = None,
) -> tuple[str, str] | None:
    """Load a PrintFormat template from DB.

    Args:
        session: DB session.
        doctype: DocType name.
        format_name: Specific format name, or None for default.

    Returns:
        Tuple of (template_content, template_type) or None.
    """
    token = _session_ctx.set(session)
    try:
        rows = await db.get_all(
            "PrintFormat",
            filters={"name": format_name}
            if format_name
            else {"ref_doctype": doctype, "is_default": True},
            fields=["template", "template_type"],
            limit=1,
        )
    finally:
        _session_ctx.reset(token)

    if rows:
        row = rows[0]
        return (str(row.template or ""), str(row.template_type or "html"))
    return None


# Letter heads


_BODY_OPEN = re.compile(r"<body\b[^>]*>", re.IGNORECASE)
_BODY_CLOSE = re.compile(r"</body\s*>", re.IGNORECASE)


async def load_letter_head(name: str | None = None) -> dict[str, Any] | None:
    """The named letterhead, else the default one; ``None`` if none / disabled."""
    filters: dict[str, Any] = {"name": name} if name else {"is_default": True}
    rows = await db.get_all(
        "LetterHead",
        filters={**filters, "disabled": False},
        fields=["name", "logo", "header", "footer"],
        limit=1,
    )
    if not rows:
        return None
    row = dict(rows[0])
    row["logo"] = await image_data_uri(row.get("logo"))
    return row


def render_letter_head(letter_head: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    """Render a letterhead's header/footer against *doc* -> ``letter_head`` context."""

    ctx = {
        "doc": doc,
        "letter_head": {"name": letter_head["name"], "logo": letter_head.get("logo")},
        "site_url": settings.app_url.rstrip("/"),
        "now": datetime.now(UTC),
    }
    env = _get_jinja_env()
    parts = {
        part: env.from_string(letter_head.get(part) or "").make_module(ctx).__html__()
        for part in ("header", "footer")
    }
    return {**ctx["letter_head"], **parts}


def apply_letter_head(html: str, letter_head: dict[str, Any]) -> str:
    """Put the rendered header right after ``<body>`` and the footer before ``</body>``."""
    header = (
        f'<div class="letter-head">{letter_head["header"]}</div>' if letter_head["header"] else ""
    )
    footer = (
        f'<div class="letter-foot">{letter_head["footer"]}</div>' if letter_head["footer"] else ""
    )
    if header:
        m = _BODY_OPEN.search(html)
        html = html[: m.end()] + header + html[m.end() :] if m else header + html
    if footer:
        matches = list(_BODY_CLOSE.finditer(html))
        html = (
            html[: matches[-1].start()] + footer + html[matches[-1].start() :]
            if matches
            else html + footer
        )
    return html


async def _template_users(meta: Any, doc: dict[str, Any]) -> dict[str, str]:
    """``id -> full name`` of the users the document names (``owner``,
    ``modified_by``, Link->User fields) - a template prints
    ``{{ users[doc.owner] }}`` rather than the bare id (#357)."""
    fields = ["owner", "modified_by"] + [
        f.fieldname for f in meta.doc.fields if f.has_trait("link") and f.options == "User"
    ]
    return await user_names(doc.get(f) for f in fields)


# The built-in print format of every DocType whose workflow collects approvals.
APPROVAL_SHEET = "approval_sheet"


async def render_print_html(
    doctype: str,
    doc: dict[str, Any],
    print_format: str | None = None,
) -> str:
    """The document's print HTML: its PrintFormat (or the standard one) + letterhead.

    A template that mentions ``letter_head`` places ``letter_head.header`` /
    ``letter_head.footer`` itself; any other gets them inserted around the body.
    """

    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        raise ValueError(f"DocType {doctype!r} not found")
    rows = await db.get_all(
        "PrintFormat",
        filters={"name": print_format}
        if print_format
        else {"ref_doctype": doctype, "is_default": True},
        fields=["template", "template_type", "letter_head", "no_letter_head"],
        limit=1,
    )
    pf = dict(rows[0]) if rows and (rows[0].template_type or "html") == "html" else None

    letter_head = None
    if not (pf and pf.get("no_letter_head")):
        loaded = await load_letter_head(pf.get("letter_head") if pf else None)
        if loaded is not None:
            letter_head = render_letter_head(loaded, doc)

    doctype_label = translate_doctype_meta({"name": doctype, "label": meta.doc.label})["label"]
    title_field = meta.get_title_field()
    title = str(doc.get(title_field) or "") if title_field != "name" else ""

    users = await _template_users(meta, doc)
    html = None
    if print_format == APPROVAL_SHEET:
        html = (
            _get_jinja_env()
            .get_template("approval_sheet.html")
            .render(
                doc=doc,
                doctype_label=doctype_label,
                title=title,
                approvals=await approval_rows(doctype, str(doc.get("name") or "")),
            )
        )
    template = str(pf.get("template") or "") if pf else ""
    if template:
        try:
            html = render_from_string(
                template,
                doc,
                doctype_label=doctype_label,
                title=title,
                fields=meta.doc.fields,
                # Built only for a template that uses it - it formats every value.
                layout=await build_print_layout(doctype, doc) if "layout" in template else [],
                letter_head=letter_head,
                users=users,
                approvals=await approval_rows(doctype, str(doc.get("name") or ""))
                if "approvals" in template or _COMPOSES.search(template)
                else [],
                **await _linked_context(doctype, doc, template),
            )
        except Exception:
            log.warning(
                "print.template_failed", doctype=doctype, print_format=print_format, exc_info=True
            )
    if html is None:
        template = ""
        layout = await build_print_layout(doctype, doc)
        html = render_standard(doctype_label, layout, doc, title=title, users=users)

    if letter_head and "letter_head" not in template:
        html = apply_letter_head(html, letter_head)
    return html


_COMPOSES = re.compile(r"\{%-?\s*(include|extends|import|from)\b")


async def _linked_context(doctype: str, doc: dict[str, Any], template: str) -> dict[str, Any]:
    """``addresses`` / ``contacts`` linked to the document (primary first) and
    ``primary_address`` / ``primary_contact`` - only for a template that names
    them or includes, extends or imports another. Each address carries
    ``display``: its lines for print, ``<br>``-joined."""
    context: dict[str, Any] = {}
    name = str(doc.get("name") or "")
    if not name:
        return context
    # A template pulling in others may use them there - unseen from here.
    composed = _COMPOSES.search(template) is not None
    if composed or "address" in template:
        addresses = await linked_docs("Address", doctype, name)
        for address in addresses:
            address["display"] = lines_html(await address_lines(address))
        context["addresses"] = addresses
        context["primary_address"] = addresses[0] if addresses else None
    if composed or "contact" in template:
        contacts = await linked_docs("Contact", doctype, name)
        context["contacts"] = contacts
        context["primary_contact"] = contacts[0] if contacts else None
    return context


def _render_fallback(doctype_label: str, layout: list[PrintSection], doc: dict[str, Any]) -> str:
    """Minimal HTML fallback when no template file exists.

    Built by hand (not through Jinja, which autoescapes) because there's no
    template to render - labels and the document name are escaped explicitly
    here; the values in *layout* are already safe HTML (:mod:`grunt.print.layout`).
    """
    rows = ""
    for section in layout:
        for column in section.columns:
            for item in column:
                if isinstance(item, PrintField):
                    rows += f"<tr><th>{escape(item.label)}</th><td>{item.value}</td></tr>\n"

    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<style>body{{font-family:Arial;margin:2cm}}h1{{color:#2D6A4F}}
table{{width:100%;border-collapse:collapse}}
th{{text-align:left;padding:6px;background:#f0f4f0;width:35%}}
td{{padding:6px;border-bottom:1px solid #eee}}</style>
</head><body>
<h1>{escape(doctype_label)}</h1>
<p>{escape(str(doc.get("name", "")))}</p>
<table>{rows}</table>
</body></html>"""
