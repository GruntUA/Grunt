"""HTML -> PDF rendering via headless Chromium (Playwright).

One predictable rendering path for every "print to PDF" feature - the document
print RPC and any app-level PDF (e.g. correspondence letters). Unlike
WeasyPrint, output does not depend on the host's Pango / cairo / fontconfig
versions: the only moving parts are the pinned ``playwright`` package and the
Chromium build it manages (``playwright install chromium``).

The input HTML must be self-contained (inline CSS, ``data:`` URIs) - no network
load is awaited beyond ``load``. ``@page`` rules in the document drive the page
size; page margins are forced to zero so the template's own padding is the
single source of whitespace.
"""

import importlib.metadata
from typing import Any

import grunt.hooks as hooks

_INSTALL_HINT = (
    "PDF generation is unavailable: Playwright / Chromium or its system libraries "
    "are not installed. Run `grunt update` (it runs `playwright install --only-shell "
    "chromium`) and, on a server (as root), `playwright install-deps chromium`."
)

_MISSING = (
    "executable doesn't exist",
    "error while loading shared libraries",
    "host system is missing dependencies",
)


class PdfEngineError(RuntimeError):
    """Playwright or its Chromium build is not installed."""


def _engine_error(exc: Exception) -> PdfEngineError | None:
    """*exc* as a missing-engine error, or None for any other failure."""
    msg = str(exc).lower()
    if any(m in msg for m in _MISSING):
        return PdfEngineError(_INSTALL_HINT)
    return None


async def check_engine() -> str:
    """Launch and close Chromium; return the Playwright version.

    Raises :class:`PdfEngineError` when Playwright, its Chromium build (a new
    Playwright release wants a new one) or the system libraries are missing.
    """
    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - env-dependent
        raise PdfEngineError(_INSTALL_HINT) from exc

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            await browser.close()
    except PlaywrightError as exc:
        if err := _engine_error(exc):
            raise err from exc
        raise
    return importlib.metadata.version("playwright")


async def html_to_pdf(html: str) -> bytes:
    """Render a self-contained HTML string to PDF bytes with headless Chromium.

    Raises :class:`PdfEngineError` when Playwright or Chromium is missing;
    any other rendering error propagates unchanged.
    """
    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - env-dependent
        raise PdfEngineError(_INSTALL_HINT) from exc

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--no-sandbox"])
            try:
                page = await browser.new_page()
                await page.emulate_media(media="print")
                await page.set_content(html, wait_until="load")
                return await page.pdf(
                    format="A4",
                    prefer_css_page_size=True,
                    print_background=True,
                    margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                )
            finally:
                await browser.close()
    except PlaywrightError as exc:
        if err := _engine_error(exc):
            raise err from exc
        raise


async def document_pdf(
    doctype: str, doc: dict[str, Any], html: str, print_format: str | None = None
) -> bytes:
    """A document's print as PDF: *html* (``render_print_html``) rendered, then
    passed through the ``after_pdf`` hooks of apps - a signature, a watermark,
    merged attachments. Each hook gets ``pdf`` (bytes), ``doctype``, ``doc``
    and ``print_format`` (``None`` - the default one) and returns new bytes or
    ``None``; a hook that raises fails the print (:func:`grunt.hooks.pipe`).
    """
    pdf = await html_to_pdf(html)
    return await hooks.pipe(
        "after_pdf",
        "pdf",
        pdf,
        check=_check_pdf,
        doctype=doctype,
        doc=doc,
        print_format=print_format,
    )


def _check_pdf(value: Any, fn: Any) -> None:
    """Every hook in the chain gets ``bytes``, not only the caller at its end."""
    if not isinstance(value, bytes):
        name = getattr(fn, "__qualname__", str(fn))
        raise TypeError(f"after_pdf hook {name} returned {type(value).__name__}, not bytes")
