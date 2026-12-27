"""DocType names are global: two apps (or an app and the core) defining the
same name would overwrite each other's definition and table.

Checked before an app's DocTypes reach the database - on ``grunt app install``,
``grunt migrate`` and ``grunt site create`` - and refused with
:class:`DoctypeConflictError`, naming every owner of each name:

* :func:`doctype_conflicts` - the JSON files on disk: the core's and those of
  the apps to be installed together;
* :func:`registry_conflicts` - the site's stored DocTypes: one created on the
  site, or left by an app no longer on disk.

Files are also refused (:class:`SharedColumnError`) when DocTypes on one table
define a shared column differently: :func:`ensure_shared_columns_agree`.

A DocType moving between apps (``adopts`` in the manifest of an app that
``depends_on`` the old owner) is not a conflict, while both still ship it.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from grunt.apps.manifest import is_app, module_names, read_manifest
from grunt.apps.required import CORE_APP
lazy from grunt.metadata.doctype import DocType
lazy from grunt.metadata.extensions import DoctypeExtension, apply_extensions
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.metadata.shared_tables import (
    SharedColumnConflict,
    column_types,
    shared_column_conflicts,
    table_of,
)
lazy from grunt.startup.doctypes import _core_doctype_files, bundled_core_doctypes

SITE = "site"  # owner of a DocType created on the site (no app)


@dataclass(frozen=True)
class DoctypeConflict:
    name: str
    owners: tuple[str, ...]

    def __str__(self) -> str:
        return f"{self.name}: {', '.join(self.owners)}"


class DoctypeConflictError(Exception):
    summary = "DocType name conflict - each name is defined by more than one owner:"
    advice = "Rename the DocType in one of them (DocType names are global)."

    def __init__(self, conflicts: Sequence[DoctypeConflict | SharedColumnConflict]) -> None:
        self.conflicts = conflicts
        lines = "\n".join(f"  {c}" for c in conflicts)
        super().__init__(f"{self.summary}\n{lines}\n{self.advice}")


class SharedColumnError(DoctypeConflictError):
    """DocTypes on one table define a shared column differently."""

    summary = "Shared table conflict - DocTypes on one table define a column differently:"
    advice = "Give the field the same type and length in each of them."


def app_doctype_names(app_dir: Path) -> dict[str, list[Path]]:
    """The DocTypes of the app at *app_dir*: name -> its JSON files (one per
    module that defines it). Read like the install does: ``<module>/doctypes/
    <Dir>/<Dir>.json``, the name from the JSON."""
    found: dict[str, list[Path]] = {}
    # A module listed twice is still one set of files.
    for module in dict.fromkeys(read_manifest(app_dir)["modules"]):
        doctypes_dir = app_dir / module / "doctypes"
        if not doctypes_dir.is_dir():
            continue
        for dt_dir in sorted(doctypes_dir.iterdir()):
            dt_file = dt_dir / f"{dt_dir.name}.json"
            if dt_dir.name.startswith((".", "_")) or not dt_file.is_file():
                continue
            name = _doctype_name(dt_file)
            if name:
                found.setdefault(name, []).append(dt_file)
    return found


def _doctype_name(dt_file: Path) -> str | None:
    """The ``name`` in a DocType JSON; ``None`` for a broken file - the install
    reports and skips it itself, so it must not stop the check."""
    try:
        data = json.loads(dt_file.read_text())
    except ValueError:
        return None
    name = data.get("name") if isinstance(data, dict) else None
    return name if isinstance(name, str) and name else None


def _core_names() -> set[str]:
    return {name for f in _core_doctype_files() if (name := _doctype_name(f))}


def takes_over(apps_dir: Path, app: str, name: str, from_app: str) -> bool:
    """Whether *app* takes over the DocType *name* from *from_app* (``adopts``)."""
    if app in (CORE_APP, SITE) or not (apps_dir / app).is_dir():
        return False
    manifest = read_manifest(apps_dir / app)
    depends_on = {d if isinstance(d, str) else d.get("name") for d in manifest["depends_on"]}
    return name in manifest["adopts"] and from_app in depends_on


def _moving(apps_dir: Path, name: str, a: str, b: str) -> bool:
    return takes_over(apps_dir, a, name, b) or takes_over(apps_dir, b, name, a)


def doctype_conflicts(apps_dir: Path, apps: Iterable[str]) -> list[DoctypeConflict]:
    """Names defined by more than one of: the core, the *apps* (dirs under
    *apps_dir*; missing ones are skipped). An app defining a name in two of
    its modules is listed twice."""
    owners: dict[str, list[str]] = {name: [CORE_APP] for name in _core_names()}
    for app in dict.fromkeys(apps):
        # Only what the install registers: a dir without an app manifest is skipped.
        if app == CORE_APP or not is_app(apps_dir / app):
            continue
        for name, files in app_doctype_names(apps_dir / app).items():
            owners.setdefault(name, []).extend([app] * len(files))

    conflicts = []
    for name, found in sorted(owners.items()):
        if len(found) < 2:
            continue
        if len(found) == 2 and found[0] != found[1] and _moving(apps_dir, name, *found):
            continue
        conflicts.append(DoctypeConflict(name, tuple(found)))
    return conflicts


def registry_conflicts(apps_dir: Path, apps: Iterable[str]) -> list[DoctypeConflict]:
    """Names of the *apps*' DocTypes the site already stores for another owner.

    A stored DocType without an app belongs to the app owning its module (a
    DocType made in the desk, then written to the app's files);
    otherwise it is the site's own. Needs the registry loaded (``load_all``).
    """
    conflicts = []
    for app in dict.fromkeys(apps):
        # Only what the install registers: a dir without an app manifest is skipped.
        if app == CORE_APP or not is_app(apps_dir / app):
            continue
        modules = module_names(read_manifest(apps_dir / app)["modules"])
        for name in sorted(app_doctype_names(apps_dir / app)):
            stored = doctype_registry._doctypes.get(name)
            if stored is None or stored.app == app:
                continue
            owner = stored.app or (None if stored.module in modules else SITE)
            if owner and not _moving(apps_dir, name, app, owner):
                conflicts.append(DoctypeConflict(name, (owner, app)))
    return conflicts


def ensure_no_conflicts(conflicts: list[DoctypeConflict]) -> None:
    if conflicts:
        raise DoctypeConflictError(conflicts)


def ensure_shared_columns_agree(
    apps_dir: Path, apps: Iterable[str], extensions: dict[str, list[DoctypeExtension]]
) -> None:
    """Refuse (SharedColumnError) DocType files - the core's and the *apps*' -
    that define a column of a shared table differently, or differently from a
    DocType made on the site. Needs the registry loaded (``load_all``).
    """
    doctypes = {dt.name: dt for dt in bundled_core_doctypes(extensions)}
    apps = [a for a in dict.fromkeys(apps) if a != CORE_APP and is_app(apps_dir / a)]
    for app in apps:
        for name, files in app_doctype_names(apps_dir / app).items():
            if any(takes_over(apps_dir, other, name, app) for other in apps if other != app):
                continue  # the new owner's copy counts
            try:
                dt = DocType.model_validate(json.loads(files[0].read_text()))
            except ValueError:
                continue  # the install reports and skips it
            doctypes[name] = apply_extensions(dt, extensions.get(name))
    conflicts = shared_column_conflicts(doctypes.values())
    if conflicts := conflicts or _conflicts_with_site(doctypes):
        raise SharedColumnError(conflicts)


def _conflicts_with_site(shipped: dict[str, DocType]) -> list[SharedColumnConflict]:
    """Conflicts of the *shipped* DocTypes new to their table with those made on
    the site - except on a column a stored shipped DocType defines there. The
    site's DocType can't follow a new release's column before that one is stored:
    refusing it would leave no way out, so ``grunt migrate`` reports it instead.
    """
    stored = {name: dt for name, dt in doctype_registry._doctypes.items() if dt.has_table}
    made_here = [dt for name, dt in stored.items() if name not in shipped]
    tables = {table_of(dt) for dt in made_here}
    settled = {
        (table_of(dt), column)
        for name, dt in stored.items()
        if name in shipped and table_of(dt) in tables
        for column in column_types(dt)
    }
    arriving = {
        name: dt
        for name, dt in shipped.items()
        if dt.has_table
        and table_of(dt) in tables
        and (name not in stored or table_of(stored[name]) != table_of(dt))
    }
    return [
        c
        for c in shared_column_conflicts([*arriving.values(), *made_here])
        if (c.doctype in arriving or c.other in arriving) and (c.table, c.column) not in settled
    ]
