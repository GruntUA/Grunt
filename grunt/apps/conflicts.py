"""DocType names are global: two apps (or an app and the core) defining the
same name would overwrite each other's definition and table.

Checked before an app's DocTypes reach the database - on ``grunt app install``,
``grunt migrate`` and ``grunt site create`` - and refused with
:class:`DoctypeConflictError`, naming every owner of each name:

* :func:`doctype_conflicts` - the JSON files on disk: the core's and those of
  the apps to be installed together;
* :func:`registry_conflicts` - the site's stored DocTypes: one created on the
  site, or left by an app no longer on disk.

A DocType moving between apps (``adopts`` in the manifest of an app that
``depends_on`` the old owner) is not a conflict, while both still ship it.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from grunt.apps.manifest import is_app, module_names, read_manifest
from grunt.apps.required import CORE_APP
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.startup.doctypes import _core_doctype_files

SITE = "site"  # owner of a DocType created on the site (no app)


@dataclass(frozen=True)
class DoctypeConflict:
    name: str
    owners: tuple[str, ...]

    def __str__(self) -> str:
        return f"{self.name}: {', '.join(self.owners)}"


class DoctypeConflictError(Exception):
    def __init__(self, conflicts: list[DoctypeConflict]) -> None:
        self.conflicts = conflicts
        lines = "\n".join(f"  {c}" for c in conflicts)
        super().__init__(
            "DocType name conflict - each name is defined by more than one owner:\n"
            f"{lines}\nRename the DocType in one of them (DocType names are global)."
        )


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
    DocType made in the desk, then exported to the app in developer mode);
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
