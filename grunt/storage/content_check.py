"""Is a file what its name says - for uploads from strangers.

A browser takes a file's type from its extension and so does everyone after
it. :func:`verified_type` looks at the bytes instead; ``store(verify=True)``
calls it for files that come through public forms. It is no antivirus: it
tells a script from a photo, not a good document from a bad one.
"""

import asyncio
import codecs
import io
import mimetypes
import zipfile
from pathlib import PurePath
from typing import BinaryIO

lazy from PIL import Image

from grunt.i18n import _

_HEAD = 64 * 1024

_RASTER = {
    "JPEG": "image/jpeg",
    "MPO": "image/jpeg",  # a phone's JPEG with a second picture inside
    "PNG": "image/png",
    "GIF": "image/gif",
    "WEBP": "image/webp",
}
#: What Pillow may try; it opens an MPO as a JPEG.
_FORMATS = ("JPEG", "PNG", "GIF", "WEBP")
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP = (b"PK\x03\x04", b"PK\x05\x06")
_OOXML = "application/vnd.openxmlformats-officedocument."
_ODF = "application/vnd.oasis.opendocument."
#: The folder an Office file of the type keeps its document in.
_OOXML_PARTS = {
    f"{_OOXML}wordprocessingml.document": "word/",
    f"{_OOXML}spreadsheetml.sheet": "xl/",
    f"{_OOXML}presentationml.presentation": "ppt/",
}
_ODF_PART = "content.xml"
_OLD_OFFICE = {
    "application/msword",
    "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint",
}
_SIGNATURES = {
    "application/pkcs7-signature",
    "application/x-pkcs7-signature",
    "application/pkcs7-mime",
}
_TEXT = {"text/plain", "text/csv", "application/json"}
#: What a name says, whatever the server's own mime.types hold.
_BY_EXTENSION = {
    ".csv": "text/csv",
    ".doc": "application/msword",
    ".docx": f"{_OOXML}wordprocessingml.document",
    ".gif": "image/gif",
    ".jpe": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".json": "application/json",
    ".odp": f"{_ODF}presentation",
    ".ods": f"{_ODF}spreadsheet",
    ".odt": f"{_ODF}text",
    ".p7s": "application/pkcs7-signature",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": f"{_OOXML}presentationml.presentation",
    ".txt": "text/plain",
    ".webp": "image/webp",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": f"{_OOXML}spreadsheetml.sheet",
    ".zip": "application/zip",
}
_BOMS = (codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)

#: How programs and scripts begin: Windows, Linux, macOS, a shebang, PHP.
_PROGRAMS = (
    b"MZ",
    b"\x7fELF",
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"#!",
    b"<?php",
    b"<?=",
)

#: Programs and web pages. None has any business before the last extension. Not ``com`` or ``pl``:
#: ``example.com.pdf`` is a fair name.
_ACTIVE_EXTENSIONS = frozenset(
    {
        *(".asp", ".aspx", ".cgi", ".jsp", ".phar", ".php", ".phtml", ".shtml"),
        *(".php3", ".php4", ".php5", ".php7", ".php8", ".htaccess"),
        *(".bat", ".cmd", ".dll", ".exe", ".jar", ".lnk", ".msi", ".ps1", ".scr", ".sh"),
        *(".hta", ".htm", ".html", ".js", ".svg", ".vbs", ".wsf"),
    }
)


class FileContentError(ValueError):
    """The content is not what the file's name says."""


def _refuse(filename: str) -> FileContentError:
    return FileContentError(
        _("The content of “%(name)s” does not match its type") % {"name": filename}
    )


def _image_type(source: BinaryIO) -> str | None:
    """The MIME type of a readable raster image, None for anything else."""
    try:
        with Image.open(source, formats=_FORMATS) as image:
            found = _RASTER.get(image.format or "")
            image.verify()
    except Exception:  # broken, not an image, or too many pixels to open safely
        return None
    return found


def _archive_names(source: BinaryIO) -> list[str]:
    try:
        with zipfile.ZipFile(source) as archive:
            return archive.namelist()
    except zipfile.BadZipFile, ValueError, NotImplementedError:
        return []


def _is_text(head: bytes) -> bool:
    return head.startswith(_BOMS) or b"\0" not in head


def _has(source: BinaryIO, *parts: str) -> bool:
    return any(name.startswith(parts) for name in _archive_names(source))


def _matches(source: BinaryIO, head: bytes, content_type: str) -> bool:
    if content_type == "application/pdf":
        return b"%PDF-" in head[:1024]  # readers allow junk before it
    if (part := _OOXML_PARTS.get(content_type)) is not None:
        # A password-protected one is an OLE container around the archive.
        return head.startswith(_OLE) or _has(source, part)
    if content_type in _OLD_OFFICE:
        # Word opens an RTF or a file of a newer format called .doc as readily.
        return head.startswith((_OLE, b"{\\rtf")) or _has(source, *_OOXML_PARTS.values(), _ODF_PART)
    if content_type.startswith(_ODF):
        return head.startswith(_OLE) or _has(source, _ODF_PART)  # a .doc called .odt
    if content_type == "application/zip":
        return head.startswith(_ZIP)
    if content_type in _SIGNATURES:
        return head.startswith((b"\x30", b"-----BEGIN"))  # DER or PEM
    if content_type in _TEXT:
        return _is_text(head)
    return True


def _verify(source: BinaryIO, filename: str, content_type: str) -> str:
    base_type = content_type.split(";")[0].strip().lower()
    *inner, last = [s.lower() for s in PurePath(filename).suffixes] or [""]
    if _ACTIVE_EXTENSIONS.intersection(inner):
        raise _refuse(filename)
    # The type is the sender's word: ``shell.php`` may come as an image/jpeg.
    if last in _ACTIVE_EXTENSIONS and mimetypes.guess_type(filename)[0] != base_type:
        raise _refuse(filename)
    # So a known extension decides: whoever opens the file goes by it.
    named = _BY_EXTENSION.get(last)
    if named and named != base_type and not {named, base_type} <= _SIGNATURES:
        base_type = content_type = named
    source.seek(0)
    head = source.read(_HEAD)
    source.seek(0)
    if (
        head.lstrip(codecs.BOM_UTF8 + b" \t\r\n")
        .lower()
        .startswith(tuple(p.lower() for p in _PROGRAMS))
        and base_type not in _TEXT
    ):
        raise _refuse(filename)
    if base_type in _RASTER.values():
        found = _image_type(source)
        if found is None:
            raise _refuse(filename)
        return found
    if not _matches(source, head, base_type):
        raise _refuse(filename)
    return content_type


async def verified_type(content: bytes | BinaryIO, filename: str, content_type: str) -> str:
    """The MIME type to store *content* under; FileContentError if it is not
    what *filename* and *content_type* say.

    A known extension outweighs *content_type*, which is the sender's word. A
    raster image under another one's name is taken for what it is: a JPEG called
    ``.png`` is a mistake of a phone, not an attack, and comes back as
    ``image/jpeg``. A stream is left at its start.
    """
    source = io.BytesIO(content) if isinstance(content, bytes | bytearray) else content
    try:
        return await asyncio.to_thread(_verify, source, filename, content_type)
    finally:
        source.seek(0)
