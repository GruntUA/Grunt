"""Bringing the files of a DocType into the site's definition - ``grunt migrate``,
``grunt doctype sync``. What the site changed stays
(:mod:`grunt.metadata.layers`); nothing here writes.
"""

import json
from collections.abc import Callable
from pathlib import Path

from fastapi import HTTPException

from grunt.log import log
from grunt.metadata import first_sync, permission_layers
from grunt.metadata.doctype import DocType
from grunt.metadata.extensions import apply_extensions, extensions_for_site
from grunt.metadata.layers import Definition, Merged, diff, merge, pick
from grunt.metadata.store import Base
from grunt.site.manager import site_cache_key


def read_source(path: Path, app: str) -> DocType:
    """The DocType of *app* in the JSON file *path*, with what the site's other
    apps add to it - as ``grunt migrate`` reads it."""
    dt = DocType.model_validate(json.loads(path.read_text(encoding="utf-8")))
    dt.app = app
    dt.permissions_base = list(dt.permissions)
    return apply_extensions(dt, extensions_for_site(site_cache_key()).get(dt.name))


def take_source(
    stored: DocType,
    base: Base | None,
    source: DocType,
    *,
    check: Callable[[DocType], None],
    core: bool = False,
) -> tuple[DocType, Base]:
    """The site's definition once its files give *source* (extensions applied),
    and the new base. *check* raises for a definition that doesn't fit together
    (``DocTypeRegistry.validate``).

    Without a base (stored before it existed) what the site changed is unknown:
    an app's DocType is taken from the file, a *core* one keeps the fields the
    site added (:mod:`grunt.metadata.first_sync`)."""
    new = source.model_dump(mode="json")
    rules = permission_layers.take_json_rules(stored, source.permissions)

    def settled(dt: DocType) -> tuple[DocType, list[str]]:
        permission_layers.apply(dt, rules)
        return dt, permission_layers.drop_missing_fields(dt)

    conflicts: list[str] = []
    if base is not None:

        def checked(definition: Definition) -> None:
            check(settled(DocType.model_validate(definition))[0])

        merged = _merge_fitting(base.definition, stored.model_dump(mode="json"), new, checked)
        dt = DocType.model_validate(merged.definition)
        conflicts = merged.conflicts
    elif core:
        dt = first_sync.merge_core(stored, source)
    else:
        dt = source.model_copy(deep=True)

    dt, dropped = settled(dt)
    if dropped:
        log.warning("doctype.rule_fields_dropped", doctype=dt.name, fields=dropped)

    differs = [c.path for c in diff(new, dt.model_dump(mode="json"))]
    if base is not None:  # reported before and still different
        conflicts += [p for p in base.conflicts if p in differs and p not in conflicts]
        unsure = [p for p in differs if p in base.unsure]
    else:  # access rules know their origin (permissions_base)
        unsure = [p for p in differs if p != "permissions"]
    if conflicts and (base is None or sorted(conflicts) != base.conflicts):
        log.warning("doctype.local_change_conflicts", doctype=dt.name, changes=conflicts)
    return dt, Base(new, sorted(conflicts), sorted(unsure))


def _merge_fitting(
    base: Definition, current: Definition, source: Definition, check: Callable[[Definition], None]
) -> Merged:
    """:func:`merge`, without the site's changes that no longer fit the files
    (``unique`` on a field that became a Section) - they'd keep the whole
    release out. Those are reported as conflicts."""

    def fits(definition: Definition) -> bool:
        try:
            check(definition)
        except HTTPException, ValueError:
            return False
        return True

    merged = merge(base, current, source)
    if fits(merged.definition) or not fits(source):
        return merged
    kept: list[str] = []
    refused: list[str] = []
    for change in diff(base, current):
        try:
            attempt = pick(base, current, [*kept, change.path])
        except ValueError:
            refused.append(change.path)
            continue
        if fits(merge(base, attempt, source).definition):
            kept.append(change.path)
        else:
            refused.append(change.path)
            log.warning(
                "doctype.local_change_dropped",
                doctype=source["name"],
                change=change.path,
                value=change.after,
            )
    merged = merge(base, pick(base, current, kept), source)
    return Merged(merged.definition, list(dict.fromkeys([*merged.conflicts, *refused])))
