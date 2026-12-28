"""Lucide icons as standalone SVG images - for ``<img src>`` and Image fields.

The shapes come from the lucide bundle the website serves (``public/js``), so
the server needs no Node packages.
"""

import re
from functools import cache
from html import escape
from pathlib import Path

_BUNDLE_DIR = Path(__file__).parents[2] / "public" / "js"
_EXPORT = re.compile(r"\ba\.([A-Z]\w*)=([\w$]+)")
_NODE = re.compile(r"[,\s]([\w$]+)=\[(\[.*?\}\])\]")
_ELEMENT = re.compile(r'\["(\w+)",\{(.*?)\}\]')
_ATTR = re.compile(r'(?:"([\w-]+)"|([A-Za-z]\w*)):(?:"([^"]*)"|(-?[\d.]+))')
_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_COLOR = re.compile(r"[0-9A-Fa-f]{6}")
_DEFAULT_COLOR = "71717a"


@cache
def _nodes() -> dict[str, str]:
    """The bundle's icons: PascalCase name -> its elements as written there."""
    path = next(_BUNDLE_DIR.glob("lucide-*.min.js"), None)
    source = path.read_text() if path else ""
    nodes = dict(_NODE.findall(source))
    return {name: nodes[var] for name, var in _EXPORT.findall(source) if var in nodes}


def _shapes(name: str) -> str:
    """The icon's SVG elements; "" for an unknown name."""
    if not _NAME.fullmatch(name):
        return ""
    node = _nodes().get("".join(part[0].upper() + part[1:] for part in name.split("-")), "")
    return "".join(
        f"<{tag} "
        + " ".join(
            f'{quoted or bare}="{escape(text or number)}"'
            for quoted, bare, text, number in _ATTR.findall(attrs)
        )
        + "/>"
        for tag, attrs in _ELEMENT.findall(node)
    )


def icon_svg(name: str, color: str = "") -> str | None:
    """Icon *name* (kebab-case) on a tinted tile, in *color* (six hex digits);
    None for an unknown icon."""
    shapes = _shapes(name)
    if not shapes:
        return None
    stroke = f"#{color if _COLOR.fullmatch(color) else _DEFAULT_COLOR}"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">'
        f'<rect width="48" height="48" rx="10" fill="{stroke}" fill-opacity=".15"/>'
        f'<g transform="translate(12 12)" fill="none" stroke="{stroke}" stroke-width="2"'
        f' stroke-linecap="round" stroke-linejoin="round">{shapes}</g></svg>'
    )


ICON_URL = "/api/v1/icons/"


def icon_url(name: str, color: str = "") -> str:
    """Address of :func:`icon_svg` (grunt.api.v1.icons)."""
    color = color.removeprefix("#")
    return f"{ICON_URL}{name}.svg" + (f"?color={color}" if _COLOR.fullmatch(color) else "")
