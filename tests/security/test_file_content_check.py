"""``store(verify=True)``: a stranger's file must be what its name says."""

import io
import zipfile

import pytest
from PIL import Image

from grunt.storage.content_check import FileContentError, verified_type
from grunt.storage.files import store

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64
WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
OPEN_TEXT = "application/vnd.oasis.opendocument.text"
PHP = b"<?php system($_GET['c']); ?>"


def _image(fmt: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(out, fmt)
    return out.getvalue()


def _archive(*names: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    return out.getvalue()


DOCX = _archive("[Content_Types].xml", "word/document.xml")
ODT = _archive("mimetype", "content.xml")
XLSX = _archive("[Content_Types].xml", "xl/workbook.xml")


@pytest.mark.parametrize(
    ("content", "name", "mime"),
    [
        (PHP, "photo.jpg", "image/jpeg"),
        (b"\n " + PHP, "photo.jpg", "image/jpeg"),
        (_image("JPEG"), "probe.php.jpg", "image/jpeg"),
        (_image("JPEG"), "probe.PHP.jpg", "image/jpeg"),
        (_image("JPEG"), "shell.php", "image/jpeg"),
        (_image("JPEG"), "a.svg", "image/jpeg"),
        (b"\xff\xd8\xff\xe0" + PHP, "photo.jpg", "image/jpeg"),
        (b"", "photo.jpg", "image/jpeg"),
        (b"<html></html>", "a.pdf", "application/pdf"),
        (b"%PDF-1.7", "invoice.exe.pdf", "application/pdf"),
        (b"<html></html>", "report.pdf", "application/octet-stream"),
        (_image("JPEG"), "report.pdf", "image/jpeg"),
        (PHP, "a.docx", "text/plain"),
        (b"MZ\x90\0", "a.doc", "application/msword"),
        (_archive("evil.js"), "a.docx", WORD),
        (XLSX, "a.docx", WORD),
        (_archive("evil.js"), "a.odt", OPEN_TEXT),
        (b"PK\x03\x04 broken", "a.docx", WORD),
        (b"\x7fELF\0\0", "a.txt", "text/plain"),
        (b"#!/bin/sh", "a.bin", "application/octet-stream"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
async def test_a_file_that_is_something_else_is_refused(content, name, mime):
    with pytest.raises(FileContentError):
        await verified_type(content, name, mime)


@pytest.mark.parametrize(
    ("content", "name", "mime"),
    [
        (_image("JPEG"), "photo.jpg", "image/jpeg"),
        (_image("PNG"), "photo.png", "image/png"),
        (_image("GIF"), "a.gif", "image/gif"),
        (_image("WEBP"), "a.webp", "image/webp"),
        (b"%PDF-1.7 ...", "лист.12.2026.pdf", "application/pdf"),
        (b"\xef\xbb\xbf\n%PDF-1.4", "example.com.pdf", "application/pdf"),
        (DOCX, "Заява v1.2.docx", WORD),
        (OLE, "protected.docx", WORD),
        (OLE, "a.doc", "application/msword"),
        (b"{\\rtf1 x}", "a.doc", "application/msword"),
        (DOCX, "a.doc", "application/msword"),
        (XLSX, "a.xlsx", EXCEL),
        (ODT, "a.odt", OPEN_TEXT),
        (ODT, "a.doc", "application/msword"),
        (OLE, "a.odt", OPEN_TEXT),
        ("Привіт".encode(), "a.txt", "text/plain"),
        ("Привіт".encode("utf-16"), "a.txt", "text/plain"),
        ("Привіт".encode("cp1251"), "a.csv", "text/csv; charset=windows-1251"),
        (b"\x30\x82\x01", "a.p7s", "application/pkcs7-signature"),
        (b"<svg/>", "a.svg", "image/svg+xml"),
        (b"anything", "a", "application/octet-stream"),
        (b"anything", "a.dwg", "application/octet-stream"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
async def test_an_honest_file_passes(content, name, mime):
    assert await verified_type(content, name, mime) == mime


async def test_a_phone_photo_with_a_second_picture_is_a_jpeg():
    out = io.BytesIO()
    first, second = (Image.new("RGB", (8, 8), c) for c in ("red", "blue"))
    first.save(out, "MPO", save_all=True, append_images=[second])
    assert await verified_type(out.getvalue(), "a.jpg", "image/jpeg") == "image/jpeg"


async def test_a_photo_under_another_image_extension_keeps_its_real_type(ctx):
    assert await verified_type(_image("JPEG"), "a.png", "image/png") == "image/jpeg"
    row = await store(_image("JPEG"), "a.png", "image/png", verify=True, compress=False)
    assert (row["file_name"], row["content_type"]) == ("a.jpg", "image/jpeg")


@pytest.mark.parametrize(
    ("content", "name", "sent", "stored"),
    [
        (b"%PDF-1.7", "a.pdf", "application/octet-stream", "application/pdf"),
        (b"a;b", "a.csv", "application/vnd.ms-excel", "text/csv"),  # Windows with Excel
        (_archive("a"), "a.zip", "application/x-zip-compressed", "application/zip"),
        (DOCX, "a.DOCX", "image/png", WORD),
        (b"\x30\x82", "a.p7s", "application/x-pkcs7-signature", "application/x-pkcs7-signature"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
async def test_a_known_extension_outweighs_the_sent_type(content, name, sent, stored):
    assert await verified_type(content, name, sent) == stored


async def test_an_image_sent_by_its_real_type_gets_its_extension(ctx):
    row = await store(_image("JPEG"), "a.png", "image/jpeg", verify=True, compress=False)
    assert (row["file_name"], row["content_type"]) == ("a.jpg", "image/jpeg")


async def test_a_stream_is_read_whole_after_the_check(ctx):
    from grunt.storage.files import read

    row = await store(io.BytesIO(DOCX), "a.docx", WORD, verify=True)
    assert await read(row["name"]) == DOCX


async def test_store_checks_only_when_asked(ctx):
    with pytest.raises(FileContentError):
        await store(PHP, "a.jpg", "image/jpeg", verify=True)
    assert not await ctx.db.count("File")
    assert await store(PHP, "a.jpg", "image/jpeg")
