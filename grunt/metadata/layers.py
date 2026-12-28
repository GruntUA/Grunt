"""A site's DocType definition against the one its files give.

Pure functions over definitions as dicts (``DocType.model_dump(mode="json")``):
:func:`diff` lists what the site changed, :func:`merge` brings in a new release
of the files without losing it, :func:`pick` applies only chosen changes - what
gets written to the files. :mod:`grunt.metadata.local_changes` connects them to
the database and the files.

A change is named by its path: ``title_field`` (a property), ``fields.phone`` (a
field added or removed), ``fields.phone.label`` (a property of a field),
``actions.approve``, ``field_order``.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal

type Definition = dict[str, Any]
type Row = dict[str, Any]

#: Not the site's to change, or kept by :mod:`grunt.metadata.permission_layers`.
_BOOKKEEPING = frozenset({"name", "app", "permissions_base", "permissions_outdated"})
#: Lists whose rows are matched by a key: property -> (path of the order, key).
_KEYED = {"fields": ("field_order", "fieldname"), "actions": ("action_order", "action")}

_EMPTY = (None, "", [], {})
#: Lists of field name lists - an entry goes with the field it names.
_INDEXES = ("indexes", "unique_together")
#: Properties naming a field, besides every ``*_field``; lists of field names.
_NAMES_FIELD = ("tree_sort_by",)
_FIELD_LISTS = ("search_fields", "list_columns", "masked_fields")
#: What an app's extension replaced in a field (:mod:`grunt.metadata.extensions`):
#: not a change by itself, it goes with the attributes it covers.
_EXT_BASE = "ext_base"


@dataclass(frozen=True, slots=True)
class Change:
    path: str
    kind: Literal["added", "removed", "changed"]
    before: Any
    after: Any


@dataclass(frozen=True, slots=True)
class Merged:
    definition: Definition
    #: Paths both the site and the files changed - the site's value was kept.
    conflicts: list[str]


def _rows(definition: Definition, prop: str) -> dict[str, Row]:
    key = _KEYED[prop][1]
    return {str(r.get(key) or r.get("label") or ""): r for r in definition.get(prop) or []}


def _same(a: Any, b: Any) -> bool:
    """Equal, or both empty: the form sends ``""`` for what the files leave out."""
    return a == b or (a in _EMPTY and b in _EMPTY)


def _reordered(before: Collection[str], after: Collection[str]) -> bool:
    """The rows both have come in a different order."""
    return [k for k in before if k in after] != [k for k in after if k in before]


def _ordered(first: Collection[str], second: Collection[str], keep: Collection[str]) -> list[str]:
    """*keep* in the order of *first*; a key only *second* has goes right after
    the one it follows there."""
    order = [k for k in first if k in keep]
    previous: str | None = None
    for key in second:
        if key not in keep:
            continue
        if key not in order:
            order.insert(0 if previous is None else order.index(previous) + 1, key)
        previous = key
    return order


def diff(base: Definition, current: Definition) -> list[Change]:
    """What *current* changed in *base*."""
    changes: list[Change] = []
    for prop in dict.fromkeys([*base, *current]):
        if prop in _BOOKKEEPING:
            continue
        if prop not in _KEYED:
            before, after = base.get(prop), current.get(prop)
            if not _same(before, after):
                changes.append(Change(prop, "changed", before, after))
            continue
        old, new = _rows(base, prop), _rows(current, prop)
        for key in dict.fromkeys([*new, *old]):
            path = f"{prop}.{key}"
            if key not in old:
                changes.append(Change(path, "added", None, new[key]))
            elif key not in new:
                changes.append(Change(path, "removed", old[key], None))
            else:
                changes += [
                    Change(f"{path}.{attr}", "changed", old[key].get(attr), new[key].get(attr))
                    for attr in dict.fromkeys([*old[key], *new[key]])
                    if attr != _EXT_BASE and not _same(old[key].get(attr), new[key].get(attr))
                ]
        if _reordered(old, new):
            changes.append(Change(_KEYED[prop][0], "changed", list(old), list(new)))
    return changes


def merge(base: Definition, current: Definition, source: Definition) -> Merged:
    """*source* - the files now - with the changes the site made to *base*.

    A row the files removed goes even if the site edited it; one the site
    removed stays removed. ``permissions`` stay the site's - the caller settles
    them (:func:`grunt.metadata.permission_layers.take_json_rules`)."""
    conflicts: list[str] = []
    merged: Definition = {}
    for prop in dict.fromkeys([*source, *current]):
        if prop in _BOOKKEEPING:
            merged[prop] = source.get(prop)
        elif prop == "permissions":
            merged[prop] = current.get(prop)
        elif prop in _KEYED:
            merged[prop] = _merge_rows(base, current, source, prop, conflicts)
        else:
            merged[prop] = _merge_value(base, current, source, prop, prop, conflicts)
    removed = _rows(base, "fields").keys() - _rows(merged, "fields").keys()
    for prop in _naming(merged, removed):
        merged[prop] = _without(merged[prop], removed)
        if _same(merged[prop], None) and not _uses(source.get(prop), removed):
            merged[prop] = source.get(prop)
        conflicts.append(prop)
    return Merged(merged, list(dict.fromkeys(conflicts)))


def _uses(value: Any, fields: Collection[str]) -> bool:
    """*value* - a field name, a list of them or a list of such lists - names
    one of *fields*."""
    if isinstance(value, list):
        return any(_uses(item, fields) for item in value)
    return isinstance(value, str) and value in fields


def _naming(definition: Definition, fields: Collection[str]) -> list[str]:
    """The properties of the DocType that name one of *fields*."""
    named = (*_INDEXES, *_FIELD_LISTS, *_NAMES_FIELD)
    return [
        prop
        for prop, value in definition.items()
        if (prop.endswith("_field") or prop in named) and _uses(value, fields)
    ]


def _without(value: Any, fields: Collection[str]) -> Any:
    if isinstance(value, list):
        return [item for item in value if not _uses(item, fields)]
    return None


def _merge_value(
    base: Row, current: Row, source: Row, key: str, path: str, conflicts: list[str]
) -> Any:
    was, site, new = base.get(key), current.get(key), source.get(key)
    if _same(site, was):
        return new
    if key != _EXT_BASE and not _same(new, was) and not _same(new, site):
        conflicts.append(path)
    return site


def _merge_rows(
    base: Definition, current: Definition, source: Definition, prop: str, conflicts: list[str]
) -> list[Row]:
    was, site, new = (_rows(d, prop) for d in (base, current, source))
    rows: dict[str, Row] = {}
    for key in dict.fromkeys([*new, *site]):
        path = f"{prop}.{key}"
        if key not in new:
            if key not in was:
                rows[key] = site[key]
            elif site[key] != was[key]:
                conflicts.append(path)
        elif key not in site:
            if key not in was:
                rows[key] = new[key]
        else:
            # Added by both: every difference is a conflict
            old = was.get(key, {})
            rows[key] = {
                attr: _merge_value(old, site[key], new[key], attr, f"{path}.{attr}", conflicts)
                for attr in dict.fromkeys([*new[key], *site[key]])
            }
    first, second = (site, new) if _reordered(was, site) else (new, site)
    return [rows[key] for key in _ordered(first, second, rows)]


def pick(base: Definition, current: Definition, paths: Collection[str]) -> Definition:
    """*base* with only those changes of *current* that *paths* name. A
    ``ValueError`` - no such change, or one names a field left out."""
    chosen = set(paths)
    if unknown := chosen - {c.path for c in diff(base, current)}:
        raise ValueError(f"no such change: {', '.join(sorted(unknown))}")
    picked: Definition = {}
    for prop in dict.fromkeys([*current, *base]):
        if prop not in _KEYED:
            picked[prop] = (current if prop in chosen or prop in _BOOKKEEPING else base).get(prop)
            continue
        old, new = _rows(base, prop), _rows(current, prop)
        rows: dict[str, Row] = {}
        for key in dict.fromkeys([*old, *new]):
            path = f"{prop}.{key}"
            if key not in old or key not in new:
                row = (new if path in chosen else old).get(key)
                if row is not None:
                    rows[key] = row
            else:
                rows[key] = _pick_row(old[key], new[key], path, chosen)
        first, second = (new, old) if _KEYED[prop][0] in chosen else (old, new)
        picked[prop] = [rows[key] for key in _ordered(first, second, rows)]
    known = _rows(base, "fields").keys() | _rows(current, "fields").keys()
    missing = known - _rows(picked, "fields").keys()
    if props := _naming(picked, missing):
        named = sorted(f for f in missing if any(_uses(picked[p], [f]) for p in props))
        raise ValueError(f"{', '.join(props)} -> {', '.join(named)}")
    return picked


def _pick_row(old: Row, new: Row, path: str, chosen: set[str]) -> Row:
    row = {
        attr: (new if f"{path}.{attr}" in chosen else old).get(attr)
        for attr in dict.fromkeys([*new, *old])
    }
    covered = {
        attr for r in (old, new) for vals in (r.get(_EXT_BASE) or {}).values() for attr in vals
    }
    if any(f"{path}.{attr}" in chosen for attr in covered):
        row[_EXT_BASE] = new.get(_EXT_BASE)
    return row
