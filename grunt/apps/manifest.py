"""App manifest - ``[project]`` and ``[tool.grunt]`` of the app's ``pyproject.toml``.

The standard ``[project]`` table holds what Python tooling knows anyway
(name, description, authors); ``[tool.grunt]`` adds what only Grunt needs::

    [project]
    name = "esign"
    description = "..."
    authors = [{ name = "Maxim S", email = "maks4a@gmail.com" }]

    [tool.grunt]
    title = "Електронний підпис"
    depends_on = ["hrm", { name = "cms", url = "https://github.com/GruntUA/cms.git" }]
    required_grunt = ">=0.5"
    modules = ["esign"]  # default: [<app dir name>]
    icon = "signature"  # lucide name; only for an app without an AppMenu of its own

An app that only extends others has no position of its own in the app list::

    [tool.grunt]
    extends = ["inventory"]  # contributes menu items (fixtures) to these apps; implies depends_on
    workspace = false        # no AppMenu of its own; default: false when extends is set
    adopts = ["CrystalFinanceItem"]  # DocTypes taken over from an app it depends on

A directory is a Grunt app when its pyproject.toml has ``[tool.grunt]``.
The version is not here - it comes from git tags (:mod:`grunt.version`).
"""

import tomllib
from pathlib import Path
from typing import Any

PYPROJECT = "pyproject.toml"


def _pyproject(app_dir: Path) -> dict[str, Any]:
    try:
        return tomllib.loads((app_dir / PYPROJECT).read_text())
    except OSError, tomllib.TOMLDecodeError:
        return {}


def python_package(app_dir: Path) -> str:
    """The app's Python package: ``[tool.grunt].modules``, else ``[project].name``;
    the directory name only without either (a worktree's directory is named
    otherwise, so tooling reads the package from the file)."""
    data = _pyproject(app_dir)
    modules = data.get("tool", {}).get("grunt", {}).get("modules")
    if modules:
        return modules[0]
    return (data.get("project", {}).get("name") or app_dir.name).replace("-", "_")


def is_app(app_dir: Path) -> bool:
    """Whether ``app_dir`` holds a Grunt app (its pyproject.toml has ``[tool.grunt]``)."""
    return "grunt" in _pyproject(app_dir).get("tool", {})


def module_names(modules: list[str] | set[str]) -> set[str]:
    """The ``module`` values DocTypes of the manifest's *modules* carry: a
    module is listed as a path (``demo/cards``), a DocType names its last
    part (``cards``)."""
    return {m.rstrip("/").rsplit("/", 1)[-1] for m in modules}


def package_roots(app_dir: Path) -> set[str]:
    """The packages the app's code is imported from: ``modules`` of its manifest
    (``demo/cards`` is in ``demo``), which need not be named after the app."""
    return {app_dir.name, *(m.split("/", 1)[0] for m in read_manifest(app_dir)["modules"])}


def read_manifest(app_dir: Path) -> dict[str, Any]:
    """The app's manifest with defaults filled in; empty values for a missing file.

    Keys: name, title, description, icon, author, email, modules, depends_on,
    extends, workspace, adopts, required_grunt.
    """
    data = _pyproject(app_dir)
    project = data.get("project", {})
    tool = data.get("tool", {}).get("grunt", {})
    author = (project.get("authors") or [{}])[0]
    name = project.get("name") or app_dir.name
    extends = list(tool.get("extends") or [])
    depends_on = list(tool.get("depends_on") or [])
    depends_on += [e for e in extends if e not in {_dep_name(d) for d in depends_on}]
    return {
        "name": name,
        "title": tool.get("title") or name,
        "description": project.get("description") or "",
        "icon": tool.get("icon") or "",
        "author": author.get("name", ""),
        "email": author.get("email", ""),
        "modules": tool.get("modules") or [app_dir.name],
        "depends_on": depends_on,
        "extends": extends,
        "workspace": bool(tool.get("workspace", not extends)),
        "adopts": list(tool.get("adopts") or []),
        "required_grunt": tool.get("required_grunt") or "",
    }


def _dep_name(entry: str | dict[str, Any]) -> str:
    return entry if isinstance(entry, str) else entry.get("name", "")


def extenders(apps_dir: Path, installed: list[str], app: str) -> list[str]:
    """The *installed* apps whose manifest ``extends`` *app*."""
    return [name for name in installed if app in read_manifest(apps_dir / name)["extends"]]
