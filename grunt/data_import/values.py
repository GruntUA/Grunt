"""Turn the cells of an imported file into field values (grunt.io DataImport).

What people paste from Excel rarely matches the stored form: ``31.12.2025``
instead of ``2025-12-31``, ``1 234,56`` instead of ``1234.56``, «Так» for a
checkbox, a Select's translated caption instead of its value, a Link target's
title instead of its id. :class:`ValueResolver` converts those, and turns what
it can't convert into a row error - the field's own ``coerce`` would quietly
store None for a number it can't read.

``value_mapping`` (``{fieldname: {"in the file": "value"}}``) is applied first:
the user's answer for values the resolver doesn't know.
"""

import re
from datetime import date, datetime, time
from typing import Any

from grunt.i18n import _
from grunt.i18n.meta import option_labels, option_values
from grunt.i18n.service import translation_service
from grunt.metadata.field import get_storage_class
lazy from grunt.db.api import GruntDB
lazy from grunt.metadata.registry import doctype_registry

_TRUE = frozenset({"1", "true", "yes", "y", "x", "+", "так", "т", "да", "✓", "✔"})
_FALSE = frozenset({"0", "false", "no", "n", "-", "ні", "н", "нет"})

# 31.12.2025, 31/12/2025, 31-12-2025, 31.12.25 - day first, as written in Ukraine.
_DMY = re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})$")
_DMY_TIME = re.compile(
    r"^(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$"
)
_SPACES = re.compile(r"[\s  ']")

#: Unresolved values listed per field for the value mapping, at most.
MAX_UNRESOLVED = 50


class CellError(ValueError):
    """A cell can't be turned into the field's value - the message is for the user."""


def _year(text: str) -> int:
    year = int(text)
    return year + 2000 if len(text) == 2 else year


def parse_date(text: str) -> date:
    m = _DMY.match(text)
    if m:
        return date(_year(m.group(3)), int(m.group(2)), int(m.group(1)))
    return date.fromisoformat(text[:10])


def parse_datetime(text: str) -> datetime:
    m = _DMY_TIME.match(text)
    if m:
        day, month, year, hour, minute, second = m.groups()
        return datetime(_year(year), int(month), int(day), int(hour), int(minute), int(second or 0))
    m = _DMY.match(text)
    if m:
        return datetime.combine(parse_date(text), time())
    return datetime.fromisoformat(text.replace(" ", "T"))


def parse_number(text: str) -> float:
    """``1 234,56`` / ``1,234.56`` / ``1.234,56`` / ``12%`` -> float."""
    s = _SPACES.sub("", text).removesuffix("%")
    if "," in s and "." in s:
        # The later one separates the decimals, the other groups thousands.
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    else:
        s = s.replace(",", ".")
    return float(s)


def _text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # an Excel number cell: 5.0 -> "5"
    return str(value).strip()


class ValueResolver:
    """Converts raw cells to the values of *meta*'s fields, caching Link lookups."""

    def __init__(self, meta: Any, value_mapping: dict[str, dict[str, Any]] | None = None):
        self.meta = meta
        self.value_mapping = value_mapping or {}
        self._links: dict[tuple[str, str], str | None] = {}
        self._select: dict[str, dict[str, str]] = {}
        self._db = GruntDB()

    async def convert(self, fieldname: str, raw: Any) -> Any:
        """The value for *fieldname* from cell *raw*; raises :class:`CellError`."""
        field = self.meta.get_field(fieldname)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return None if field is None or get_storage_class(field.fieldtype) != "text" else ""
        mapped = self.value_mapping.get(fieldname) or {}
        key = _text(raw)
        if key in mapped:
            return mapped[key]
        if field is None:
            return raw
        try:
            return await self._convert(field, raw, key)
        except CellError:
            raise
        except (ValueError, TypeError, OverflowError) as exc:
            raise CellError(
                _("“%(value)s” is not a valid value for “%(field)s”")
                % {"value": key, "field": field.label or field.fieldname}
            ) from exc

    async def _convert(self, field: Any, raw: Any, text: str) -> Any:
        storage = get_storage_class(field.fieldtype)
        if storage == "bool":
            if isinstance(raw, bool):
                return raw
            low = text.lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
            raise ValueError(text)
        if storage == "date":
            if isinstance(raw, datetime):
                return raw.date()
            return raw if isinstance(raw, date) else parse_date(text)
        if storage == "datetime":
            if isinstance(raw, datetime):
                return raw
            return datetime.combine(raw, time()) if isinstance(raw, date) else parse_datetime(text)
        if storage in ("int", "float"):
            if isinstance(raw, bool):
                raise ValueError(text)
            number = raw if isinstance(raw, int | float) else parse_number(text)
            if storage == "int":
                if float(number) != int(number):
                    raise ValueError(text)
                return int(number)
            return float(number)
        if field.has_trait("link") and field.options:
            return await self._link(field, text)
        if field.has_trait("options") and field.fieldtype == "Select":
            return self._select_value(field, text)
        return raw if isinstance(raw, str) else text

    def _select_value(self, field: Any, text: str) -> str:
        lookup = self._select.get(field.fieldname)
        if lookup is None:
            lookup = {}
            values = option_values(field.options)
            for lang in sorted(translation_service.supported_langs()):
                ctx = f"select:{self.meta.name}.{field.fieldname}"
                for value, caption in option_labels(field.options, ctx, lang).items():
                    lookup.setdefault(caption.lower(), value)
            for value in values:  # the value itself wins over a caption
                lookup[value.lower()] = value
            self._select[field.fieldname] = lookup
        found = lookup.get(text.lower())
        if found is None:
            raise CellError(
                _("“%(value)s” is not one of the options of “%(field)s”")
                % {"value": text, "field": field.label or field.fieldname}
            )
        return found

    async def _link(self, field: Any, text: str) -> str:
        target = str(field.options)
        key = (target, text)
        if key not in self._links:
            self._links[key] = await self._find_link(target, text)
        found = self._links[key]
        if found is None:
            raise CellError(
                _("“%(value)s” not found in “%(doctype)s”") % {"value": text, "doctype": target}
            )
        return found

    async def _find_link(self, target: str, text: str) -> str | None:
        meta = await doctype_registry.get_meta(target)
        if meta is None:
            return text
        if await self._db.get_all(target, filters={"name": text}, fields=["name"], limit=1):
            return text
        title = meta.title_field
        if not title or title == "name" or meta.get_field(title) is None:
            return None
        rows = await self._db.get_all(target, filters={title: text}, fields=["name"], limit=2)
        if len(rows) > 1:
            raise CellError(
                _("“%(value)s” matches several records of “%(doctype)s” - use the ID")
                % {"value": text, "doctype": target}
            )
        return str(rows[0]["name"]) if rows else None


async def unresolved_values(
    resolver: ValueResolver, columns: dict[str, list[Any]]
) -> dict[str, list[str]]:
    """``{fieldname: [cell, ...]}`` - the distinct cells of each mapped column
    the resolver can't convert (at most :data:`MAX_UNRESOLVED` each)."""
    out: dict[str, list[str]] = {}
    for fieldname, cells in columns.items():
        seen: set[str] = set()
        bad: list[str] = []
        for cell in cells:
            key = _text(cell) if cell is not None else ""
            if not key or key in seen:
                continue
            seen.add(key)
            try:
                await resolver.convert(fieldname, cell)
            except CellError:
                bad.append(key)
                if len(bad) >= MAX_UNRESOLVED:
                    break
        if bad:
            out[fieldname] = bad
    return out
