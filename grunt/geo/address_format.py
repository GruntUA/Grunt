"""An address as text - the country's template (``Country.address_template``)
or the built-in one (``templates/address/<code>.jinja``, else ``default.jinja``).

A template is Jinja, rendered in a sandbox with the Address fields plus
``country_title``, ``region_title`` and ``city_title`` (the names in the
reader's language where the directory has them). Each output line is one
line of the address; empty lines and stray separators are dropped, so a
template can mention every field without ``{% if %}`` around each.
"""

import re
from functools import cache
from pathlib import Path
from typing import Any

from jinja2 import TemplateError
from markupsafe import Markup, escape
lazy from jinja2.sandbox import SandboxedEnvironment

from grunt.db.api import GruntDB
from grunt.i18n.service import translation_service
from grunt.log import log
lazy from grunt.geo.doctypes.City.city import City
lazy from grunt.geo.doctypes.Region.region import Region

# Built-in templates: ``<country code>.jinja``, else ``default.jinja``.
_TEMPLATE_DIR = Path(__file__).parent / "templates" / "address"
_DEFAULT = "default"

_ADDRESS_FIELDS = ("street", "building", "apartment", "zip_code", "city_text", "address_type")
_SEPARATORS = re.compile(r"^[\s,;]+|[\s,;]+$")
_REPEATED = re.compile(r"\s*,(\s*,)+\s*")

_env: Any = None


def _environment() -> Any:
    global _env
    if _env is None:
        _env = SandboxedEnvironment(autoescape=False, trim_blocks=True, lstrip_blocks=True)
    return _env


@cache
def builtin_template(country: str = _DEFAULT) -> str:
    """The built-in template of *country* (its code): ``templates/address/<code>.jinja``,
    else ``default.jinja``."""
    path = _TEMPLATE_DIR / f"{country}.jinja"
    if not country.isalnum() or not path.is_file():
        path = _TEMPLATE_DIR / f"{_DEFAULT}.jinja"
    return path.read_text()


def check_template(template: str) -> str | None:
    """The syntax error of *template*, or ``None`` when it compiles."""
    try:
        _environment().from_string(template)
    except TemplateError as exc:
        return str(exc)
    return None


def render_lines(template: str, context: dict[str, Any]) -> list[str]:
    """*template* rendered with *context*, as clean non-empty lines."""
    text = _environment().from_string(template).render(**context)
    lines = []
    for line in text.splitlines():
        line = _SEPARATORS.sub("", _REPEATED.sub(", ", line)).strip()
        if line:
            lines.append(re.sub(r"\s{2,}", " ", line))
    return lines


# Country by name, not class: its controller imports this module (check_template).
_COUNTRY = "Country"


async def _title(doctype: type[Any] | str, name: str | None) -> tuple[str, dict[str, Any]]:
    """The directory entry's title in the reader's language, and its row."""
    if not name:
        return "", {}
    fields = ["title", "title_uk"] + (["address_template"] if doctype == _COUNTRY else [])
    found = await GruntDB().get_value(doctype, name, fields, as_dict=True)
    row = dict(getattr(found, "data", found) or {})
    local = row.get("title_uk") if translation_service.get_lang().startswith("uk") else None
    return str(local or row.get("title") or name), row


async def address_context(address: Any) -> tuple[dict[str, Any], str]:
    """Template variables of *address* (a dict or an Address) and its template."""
    get = address.get if isinstance(address, dict) else lambda k: getattr(address, k, None)
    country_title, country = await _title(_COUNTRY, get("country"))
    region_title, _region = await _title(Region, get("region"))
    city_title = get("city_text") or (await _title(City, get("city")))[0]
    context = {f: get(f) or "" for f in _ADDRESS_FIELDS}
    context.update(
        country=get("country") or "",
        region=get("region") or "",
        city=get("city") or "",
        country_title=country_title,
        region_title=region_title,
        city_title=city_title or "",
    )
    template = country.get("address_template") or builtin_template(str(get("country") or _DEFAULT))
    return context, template


async def address_lines(address: Any) -> list[str]:
    """*address* as lines of text - its country's template, else the generic one."""
    context, template = await address_context(address)
    try:
        return render_lines(template, context)
    except Exception:
        log.warning("address.template_failed", country=context["country"], exc_info=True)
        return render_lines(builtin_template(), context)


def lines_html(lines: list[str]) -> Markup:
    """Address lines for a print template - escaped, one per ``<br>``."""
    return Markup("<br>").join(escape(line) for line in lines)
