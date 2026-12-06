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
(``own``) one field on a site is refused on ``grunt app install`` / ``migrate``
/ ``site create`` (:func:`ensure_no_owner_conflicts`).

One process serves every site of the bench and loads the apps of all of them,
so lookups see only the apps installed on the active site.
"""

import time
from collections.abc import Mapping
from typing import Literal, cast, get_args

from grunt.site.manager import current_site, site_manager

Mode = Literal["own", "fill", "suggest"]
MODES: frozenset[str] = frozenset(get_args(Mode))

# doctype -> field -> mode, as an app declares it in hooks (plain strings,
# checked by normalized_sources)
FieldSources = Mapping[str, Mapping[str, str]]

# app -> hooks module -> doctype -> field -> mode
_REGISTRY: dict[str, dict[str, dict[str, dict[str, Mode]]]] = {}

_SITE_APPS_TTL = 10.0  # seconds: grunt.site changes only on install / uninstall
_site_apps_cache: dict[str, tuple[float, frozenset[str] | None]] = {}
_bench_apps_cache: list[frozenset[str]] = []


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
        out.setdefault(doctype, {})  # ``{"Department": {}}`` - notes only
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


def register_field_sources(app: str, mapping: FieldSources, *, part: str = "") -> None:
    """Record *app*'s declaration from one hooks module (*part*), replacing what
    that module declared before; an app's modules add up."""
    _REGISTRY.setdefault(app, {})[part] = normalized_sources(mapping)


def _site_apps() -> frozenset[str] | None:
    """Apps installed on the active site (``None`` - no site, or one that lists
    no apps (a test site): every app)."""
    site = current_site.get()
    if not site:
        return None
    now = time.monotonic()
    cached = _site_apps_cache.get(site)
    if cached is None or now - cached[0] > _SITE_APPS_TTL:
        config = site_manager.get_site_config(site)
        apps = config.get("installed_apps")
        cached = (now, frozenset(apps) if isinstance(apps, list) else None)
        _site_apps_cache[site] = cached
    return cached[1]


def _bench_apps() -> frozenset[str]:
    """Apps on disk in the bench - the ones a site may or may not have."""
    if not _bench_apps_cache:
        apps_dir = site_manager.bench_dir / "apps"
        found = {d.name for d in apps_dir.iterdir() if d.is_dir()} if apps_dir.is_dir() else set()
        _bench_apps_cache.append(frozenset(found))
    return _bench_apps_cache[0]


def _active() -> dict[str, dict[str, dict[str, Mode]]]:
    """app -> doctype -> field -> mode, for the apps of the active site."""
    site_apps = _site_apps()
    out: dict[str, dict[str, dict[str, Mode]]] = {}
    for app, parts in _REGISTRY.items():
        if site_apps is not None and app not in site_apps and app in _bench_apps():
            continue  # another site's app (loaded in this process for that site)
        merged = out.setdefault(app, {})
        for mapping in parts.values():
            for doctype, fields in mapping.items():
                merged.setdefault(doctype, {}).update(fields)
    return out


def field_mode(doctype: str, field: str, source: str) -> Mode | None:
    """How *source* may write *doctype*.*field* (``None`` - not at all)."""
    return _active().get(source, {}).get(doctype, {}).get(field)


def has_sources(doctype: str) -> bool:
    """Whether any app of this site declares *doctype* (even with no fields)."""
    return any(doctype in mapping for mapping in _active().values())


def field_owner(doctype: str) -> dict[str, str]:
    """``{fieldname: app}`` for the fields of *doctype* an app owns."""
    return {
        field: app
        for app, mapping in _active().items()
        for field, mode in mapping.get(doctype, {}).items()
        if mode == "own"
    }
