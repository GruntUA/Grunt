"""``after_pdf`` hooks (#487) - an app post-processes a document's PDF (a
signature, a watermark, merged attachments) wherever the core prints one:
the print endpoint, a document e-mailed with its print, a notification's PDF.
"""

from collections import defaultdict

import pytest

import grunt.hooks as hooks
from grunt.print import pdf as pdf_mod

pytestmark = pytest.mark.asyncio


@pytest.fixture
def registered(monkeypatch):
    """Hooks added in a test leave the registries afterwards."""
    monkeypatch.setattr(hooks, "HOOK_REGISTRY", defaultdict(list))
    monkeypatch.setattr(hooks, "DOC_EVENT_REGISTRY", defaultdict(lambda: defaultdict(list)))


@pytest.fixture
def rendered(monkeypatch):
    """Chromium left out: the "PDF" is the HTML's bytes."""

    async def fake(html: str) -> bytes:
        return html.encode()

    monkeypatch.setattr(pdf_mod, "html_to_pdf", fake)


async def test_hooks_run_in_order_each_on_the_last_result(registered, rendered):
    seen: dict = {}

    @hooks.on("after_pdf", priority=1)
    def stamp(pdf: bytes, doctype: str, print_format: str | None) -> bytes:
        seen["first"] = (doctype, print_format)
        return pdf + b"|stamp"

    @hooks.on_doc("*", "after_pdf")
    async def untouched(pdf: bytes) -> None:
        seen["any"] = pdf  # None - the PDF stays as it is

    @hooks.on_doc("Invoice", "after_pdf")
    async def sign(pdf: bytes, doc: dict, **kwargs) -> bytes:
        seen["kwargs"] = sorted(kwargs)
        return pdf + b"|signed:" + doc["name"].encode()

    @hooks.on_doc("Order", "after_pdf")
    async def other(pdf: bytes) -> bytes:
        raise AssertionError("another DocType's hook")

    result = await pdf_mod.document_pdf("Invoice", {"name": "INV-1"}, "<p>x</p>", "Fancy")

    assert result == b"<p>x</p>|stamp|signed:INV-1"
    assert seen["first"] == ("Invoice", "Fancy")
    assert seen["any"] == b"<p>x</p>|stamp"
    assert seen["kwargs"] == ["doctype", "event", "print_format"]


async def test_without_hooks_the_pdf_is_as_rendered(registered, rendered):
    assert await pdf_mod.document_pdf("Invoice", {"name": "INV-1"}, "<p>x</p>") == b"<p>x</p>"


async def test_a_failing_hook_fails_the_print(registered, rendered):
    """Fail closed: an unsigned PDF must not go out as if it were signed."""

    @hooks.on_doc("Invoice", "after_pdf")
    async def sign(pdf: bytes) -> bytes:
        raise RuntimeError("signing service down")

    with pytest.raises(RuntimeError, match="signing service down"):
        await pdf_mod.document_pdf("Invoice", {"name": "INV-1"}, "<p>x</p>")


async def test_a_hook_must_return_bytes(registered, rendered):
    @hooks.on("after_pdf")
    def wrong(pdf: bytes) -> str:
        return "not a pdf"

    with pytest.raises(TypeError, match="str"):
        await pdf_mod.document_pdf("Invoice", {"name": "INV-1"}, "<p>x</p>")


async def test_the_next_hook_never_sees_a_non_bytes_pdf(registered, rendered):
    """Checked after each hook, not only at the end: a later hook that turns
    the value back into bytes does not hide the earlier one's bytearray."""
    seen = []

    @hooks.on("after_pdf")
    def loose(pdf: bytes) -> bytearray:
        return bytearray(pdf)

    @hooks.on_doc("Invoice", "after_pdf")
    def strict(pdf: bytes) -> bytes:
        seen.append(type(pdf))
        return bytes(pdf)

    with pytest.raises(TypeError, match="loose.*bytearray"):
        await pdf_mod.document_pdf("Invoice", {"name": "INV-1"}, "<p>x</p>")
    assert seen == []


async def test_the_print_endpoint_serves_the_hooked_pdf(ctx, registered, rendered):
    from grunt.api.v1.document.export import print as print_doc

    @hooks.on_doc("ToDo", "after_pdf")
    async def watermark(pdf: bytes, doc: dict) -> bytes:
        return pdf + b"|watermark:" + doc["name"].encode()

    todo = await ctx.new_doc("ToDo", {"description": "Print me"})
    response = await print_doc("ToDo", todo["name"], fmt="pdf")

    assert response.media_type == "application/pdf"
    assert bytes(response.body).endswith(b"|watermark:" + todo["name"].encode())
