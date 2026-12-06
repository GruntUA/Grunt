"""Field owners - which app may write which field of a DocType, and how.

An app declares in its ``hooks.py``::

    field_sources = {
        "Employee": {"idoc_login": "fill", "position": "suggest"},
    }

* ``own`` - the app is the field's source of truth: it writes the field and
  people see it read-only;
* ``fill`` - the app fills the field while it is empty;
* ``suggest`` - the app only proposes a change (a ``ChangeSuggestion``) that a
  person accepts or rejects.

A field nobody declares is left alone by every integration. Two apps owning
(``own``) one field is refused: on ``grunt app install`` / ``migrate`` /
``site create`` (:func:`ensure_no_owner_conflicts`) and when hooks load.
"""

from collections.abc import Mapping
from typing import Literal, cast, get_args

Mode = Literal["own", "fill", "suggest"]
MODES: frozenset[str] = frozenset(get_args(Mode))

# doctype -> field -> mode, as an app declares it in hooks (plain strings,
# checked by normalized_sources)
FieldSources = Mapping[str, Mapping[str, str]]

# app -> doctype -> field -> mode
_REGISTRY: dict[str, dict[str, dict[str, Mode]]] = {}


class FieldOwnerConflictError(Exception):
    def __init__(self, conflicts: list[tuple[str, str, list[str]]]) -> None:
        self.conflicts = conflicts
        lines = "\n".join(f"  {dt}.{field}: {', '.join(apps)}" for dt, field, apps in conflicts)
        super().__init__(
            "Field owner conflict - each field is owned (own) by more than one app:\n"
            f"{lines}\nLet one app own the field; the others can fill or suggest it."
        )


def normalized_sources(mapping: FieldSources) -> dict[str, dict[str, Mode]]:
    out: dict[str, dict[str, Mode]] = {}
    for doctype, fields in mapping.items():
        for field, mode in fields.items():
            if mode not in MODES:
                raise ValueError(
                    f"field_sources: {doctype}.{field} - unknown mode {mode!r} "
                    f"(one of {', '.join(sorted(MODES))})"
                )
            out.setdefault(doctype, {})[field] = cast(Mode, mode)
    return out


def own_conflicts(mappings: Mapping[str, FieldSources]) -> list[tuple[str, str, list[str]]]:
    """``(doctype, field, apps)`` for every field more than one app owns."""
    owners: dict[tuple[str, str], list[str]] = {}
    for app, mapping in mappings.items():
        for doctype, fields in mapping.items():
            for field, mode in fields.items():
                if mode == "own":
                    owners.setdefault((doctype, field), []).append(app)
    return [
        (doctype, field, sorted(apps))
        for (doctype, field), apps in sorted(owners.items())
        if len(apps) > 1
    ]


def ensure_no_owner_conflicts(mappings: Mapping[str, FieldSources]) -> None:
    if conflicts := own_conflicts(mappings):
        raise FieldOwnerConflictError(conflicts)


def register_field_sources(app: str, mapping: FieldSources) -> None:
    """Record *app*'s declaration, replacing what it declared before."""
    normalized = normalized_sources(mapping)
    others = {a: m for a, m in _REGISTRY.items() if a != app}
    ensure_no_owner_conflicts(others | {app: normalized})
    _REGISTRY[app] = normalized


def field_mode(doctype: str, field: str, source: str) -> Mode | None:
    """How *source* may write *doctype*.*field* (``None`` - not at all)."""
    return _REGISTRY.get(source, {}).get(doctype, {}).get(field)


def has_sources(doctype: str) -> bool:
    """Whether any app declares fields of *doctype*."""
    return any(doctype in mapping for mapping in _REGISTRY.values())


def field_owner(doctype: str) -> dict[str, str]:
    """``{fieldname: app}`` for the fields of *doctype* an app owns."""
    return {
        field: app
        for app, mapping in _REGISTRY.items()
        for field, mode in mapping.get(doctype, {}).items()
        if mode == "own"
    }
