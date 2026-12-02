"""File previews: WebP thumbnails for images and PDFs, made at upload and served
through the same signed get_content URL."""

import io
from urllib.parse import parse_qs, urlparse

import pytest
from PIL import Image

from grunt.storage.thumbnails import THUMB_WIDTH, make_thumbnail
from tests.support import my_id

M = "/api/v1/method/grunt.storage.doctypes.File.file"


def _png(w: int = 1600, h: int = 900) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 40, 40)).save(buf, "PNG")
    return buf.getvalue()


def _pdf() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1240, 1754), (255, 255, 255)).save(buf, "PDF")
    return buf.getvalue()


def _size(webp: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(webp)) as img:
        assert img.format == "WEBP"
        return img.size


@pytest.mark.asyncio
async def test_image_thumbnail_is_small_webp():
    thumb = await make_thumbnail(_png(), "image/png")
    assert thumb is not None
    assert _size(thumb)[0] == THUMB_WIDTH


@pytest.mark.asyncio
async def test_pdf_first_page_thumbnail():
    thumb = await make_thumbnail(_pdf(), "application/pdf")
    assert thumb is not None
    w, h = _size(thumb)
    assert w == THUMB_WIDTH and h > w  # portrait A4 page


@pytest.mark.asyncio
async def test_unsupported_or_broken_files_get_no_thumbnail():
    assert await make_thumbnail(b"plain text", "text/plain") is None
    assert await make_thumbnail(b"%PDF-1.4 garbage", "application/pdf") is None


@pytest.mark.asyncio
async def test_uploaded_pdf_serves_signed_thumbnail(client, auth_headers):
    up = await client.post(
        f"{M}.upload",
        files={"file": ("scan.pdf", _pdf(), "application/pdf")},
        data={"attached_to_doctype": "User", "attached_to_id": await my_id(client, auth_headers)},
        headers=auth_headers,
    )
    assert up.status_code == 200, up.text
    thumb_url = up.json()["data"]["thumbnail_url"]
    assert "&thumb=1" in thumb_url and "&sig=" in thumb_url

    # Private attachment, no token — the signature alone opens the preview.
    r = await client.get(thumb_url)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/webp"
    assert _size(r.content)[0] == THUMB_WIDTH

    file_id = parse_qs(urlparse(thumb_url).query)["file_id"][0]
    listed = await client.get(f"{M}.get_list", params={"search": "scan"}, headers=auth_headers)
    [item] = [i for i in listed.json()["data"]["items"] if i["name"] == file_id]
    assert "&thumb=1" in item["thumbnail_url"]


@pytest.mark.asyncio
async def test_thumbnail_width_is_capped_and_never_upscaled():
    wide = await make_thumbnail(_png(), "image/png", 960)
    assert wide is not None and _size(wide)[0] == 960
    small = await make_thumbnail(_png(300, 200), "image/png", 1600)
    assert small is not None and _size(small)[0] == 300


def test_srcset_only_for_stored_files():
    from grunt.storage.files import CONTENT_URL, image_srcset, sized_url

    url = CONTENT_URL.format("abc")
    assert sized_url(url, 960) == f"{url}&w=960"
    assert image_srcset(url) == f"{url}&w=480 480w, {url}&w=960 960w, {url}&w=1600 1600w"
    # Static assets and unknown widths stay as they are.
    assert sized_url("/assets/app/logo.png", 960) == "/assets/app/logo.png"
    assert sized_url(url, 123) == url
    assert image_srcset("/assets/app/logo.png") == ""


@pytest.mark.asyncio
async def test_public_image_serves_sized_previews_cacheable(client, auth_headers):
    up = await client.post(
        f"{M}.upload",
        files={"file": ("cover.png", _png(), "image/png")},
        data={"is_public": "true"},
        headers=auth_headers,
    )
    assert up.status_code == 200, up.text
    url = up.json()["data"]["url"]

    r = await client.get(url + "&w=960")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/webp"
    assert _size(r.content)[0] == 960
    # Website images may sit in a shared cache (CDN).
    assert r.headers["cache-control"].startswith("public")

    again = await client.get(url + "&w=960", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304

    # A width outside WEB_WIDTHS gets the original (stored compressed, as WebP).
    original = await client.get(url + "&w=123")
    assert original.status_code == 200
    assert original.headers["content-type"] == "image/webp"
    assert _size(original.content) == (1600, 900)
