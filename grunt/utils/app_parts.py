"""Parts added to an existing app by ``grunt app add`` (the frontend, api.py, file sources).

Every function writes from a template and refuses to overwrite a file unless
``force`` - the files are the developer's from then on.
"""

import re
from pathlib import Path

from grunt.apps.manifest import read_manifest
from grunt.utils.codegen import render_template


class AppPartError(Exception):
    """Bad input or an existing file - the message is for the user."""


def _module(app_dir: Path) -> str:
    modules = read_manifest(app_dir).get("modules") or [app_dir.name]
    return modules[0]


def _write(path: Path, content: str, force: bool) -> Path:
    if path.exists() and not force:
        raise AppPartError(f"{path} already exists (use --force to overwrite)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def add_frontend(app_dir: Path, force: bool = False) -> list[Path]:
    """``tsconfig.json`` for desk/ and file_sources/ (replaces the plain ``jsconfig.json``).

    Idempotent without ``force``: an existing tsconfig is kept.
    """
    tsconfig = app_dir / "tsconfig.json"
    if tsconfig.exists() and not force:
        return []
    written = [
        _write(
            tsconfig,
            render_template("app/tsconfig.json.jinja", {"module": _module(app_dir)}),
            force=True,
        )
    ]
    # Both would claim the same files; the tsconfig covers the client scripts too.
    (app_dir / "jsconfig.json").unlink(missing_ok=True)
    (app_dir / "desk").mkdir(exist_ok=True)
    return written


def add_api(app_dir: Path, force: bool = False) -> Path:
    """``<module>/api.py`` with an example ``@whitelist(method="GET")`` method."""
    meta = read_manifest(app_dir)
    module = _module(app_dir)
    content = render_template(
        "app/api.py.jinja",
        {"app_name": app_dir.name, "module": module, "title": meta.get("title") or app_dir.name},
    )
    return _write(app_dir / module / "api.py", content, force)


def _pascal(value: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in re.split(r"[-_\s]+", value) if p)


def lucide_component(icon: str) -> str:
    """``scan-line`` / ``ScanLine`` -> ``ScanLine`` (the @lucide/vue export)."""
    name = _pascal(icon)
    if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", name):
        raise AppPartError(f"'{icon}': not a Lucide icon name (e.g. scan-line)")
    return name


def add_file_source(
    app_dir: Path,
    name: str,
    label: str,
    icon: str = "file-plus",
    wide: bool = False,
    force: bool = False,
) -> list[Path]:
    """``file_sources/<name>.ts`` + its dialog ``desk/<Name>Dialog.vue`` and the
    dialog's spec (+ the frontend)."""
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise AppPartError(f"'{name}': a file source name is lower snake_case")
    if not label.strip():
        raise AppPartError("--label must not be empty")
    component = f"{_pascal(name)}Dialog"
    ctx = {
        "name": name,
        "label": label.replace("\\", "\\\\").replace("'", "\\'"),
        "icon": lucide_component(icon),
        "wide": wide,
        "component": component,
    }
    source = app_dir / "file_sources" / f"{name}.ts"
    dialog = app_dir / "desk" / f"{component}.vue"
    spec = app_dir / "desk" / f"{component}.spec.ts"
    for path in (source, dialog, spec):
        if path.exists() and not force:
            raise AppPartError(f"{path} already exists (use --force to overwrite)")
    written = add_frontend(app_dir)
    written.append(_write(source, render_template("app/file_source.ts.jinja", ctx), force=True))
    written.append(
        _write(dialog, render_template("app/file_source_dialog.vue.jinja", ctx), force=True)
    )
    written.append(
        _write(spec, render_template("app/file_source_dialog.spec.ts.jinja", ctx), force=True)
    )
    return written
