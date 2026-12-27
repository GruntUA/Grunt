"""DocType file scaffold - generates boilerplate files for new DocTypes.

Writes the colocated file structure of a DocType to disk, when asked
(:func:`grunt.metadata.local_changes.write_to_app` - saving never does)::

    {package}/{module}/doctypes/{Name}/
        {Name}.json - DocType metadata (always overwritten)
        {Name}.py - Python controller with auto-generated types
        {Name}.js - Client script (only if missing)
"""

import json
from pathlib import Path

from grunt.log import log
from grunt.metadata.field import DocField
from grunt.site.manager import site_manager
from grunt.utils.codegen import (
    build_controller_context,
    render_template,
    sync_controller_types,
)
from grunt.utils.files import write_atomic
from grunt.utils.strings import to_snake_case
lazy from grunt.metadata.doctype import DocType
lazy from grunt.metadata.extensions import export_extensions, extension_files, without_extensions


def _build_scaffold_context(
    doctype_name: str, fields: list[DocField], py_path: Path | None = None
) -> dict:
    """Jinja context for a new DocType controller - the same types block ``sync-types`` writes."""
    return build_controller_context(doctype_name, [f.model_dump() for f in fields], py_path)


# Helpers

_GRUNT_ROOT = Path(__file__).parent.parent  # grunt/metadata/ -> grunt/


def _package_root(app_name: str) -> Path | None:
    """Python package of *app_name*: ``grunt/`` for the core, else ``apps/{app}/{app}/``."""
    if app_name == "grunt":
        return _GRUNT_ROOT
    root = site_manager.bench_dir / "apps" / app_name / app_name
    return root if root.is_dir() else None


def _doctypes_dir(root: Path, module: str) -> Path:
    """``doctypes/`` of *module* - the package's own when the module is the app itself."""
    return root / "doctypes" if module in ("", root.name) else root / module / "doctypes"


def _json_module(path: Path) -> str | None:
    """``module`` declared in a DocType JSON file (None if unreadable or absent)."""
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("module")
    except OSError, ValueError:
        return None


def find_doctype_dir(dt: DocType, app_name: str | None = None) -> Path | None:
    """Directory for *dt*'s files: where its JSON already lives, else its module's ``doctypes/``.

    Without *app_name* every app package is scanned for the module.
    """
    if app_name:
        roots = [_package_root(app_name)]
    else:
        apps_dir = site_manager.bench_dir / "apps"
        app_dirs = sorted(apps_dir.iterdir()) if apps_dir.is_dir() else []
        roots = [_package_root(d.name) for d in app_dirs if d.is_dir()]

    for root in filter(None, roots):
        for existing in root.glob(f"**/doctypes/{dt.name}/{dt.name}.json"):
            # A same-named DocType of another module is not ours - never overwrite it.
            if _json_module(existing) in (None, dt.module):
                return existing.parent

    for root in filter(None, roots):
        doctypes_dir = _doctypes_dir(root, dt.module)
        if app_name or doctypes_dir.parent.is_dir():
            return doctypes_dir / dt.name
    return None


def owning_app(dt: DocType) -> str | None:
    """The app whose package has *dt*'s module."""
    folder = find_doctype_dir(dt)
    if folder is None:
        return None
    if folder.is_relative_to(_GRUNT_ROOT):
        return "grunt"
    return folder.relative_to(site_manager.bench_dir / "apps").parts[0]


def _controller_file(dt_dir: Path, name: str) -> Path:
    """Existing controller (``{snake}.py`` or ``{Name}.py``), else ``{Name}.py`` to create."""
    snake = dt_dir / f"{to_snake_case(name)}.py"
    return snake if snake.exists() else dt_dir / f"{name}.py"


def doctype_files(dt: DocType) -> list[Path]:
    """The files :func:`export_doctype_files` may write or remove."""
    files = extension_files(dt)
    if folder := find_doctype_dir(dt, app_name=dt.app or None):
        files += [
            folder / f"{dt.name}.json",
            _controller_file(folder, dt.name),
            folder / f"{dt.name}.js",
        ]
    return files


def export_doctype_files(dt: DocType, app_name: str | None = None) -> str | None:
    """Write DocType metadata and scaffold files to disk.

    Creates ``{package}/{module}/doctypes/{Name}/`` (``{package}/doctypes/{Name}/``
    when the module is the app package itself) with:
    - ``{Name}.json`` - always overwritten with current metadata
    - ``{Name}.py`` - controller with auto-generated type hints
    - ``{Name}.js`` - client script (only if missing)

    An existing ``{Name}.json`` anywhere in the app package wins over the
    computed location, so a DocType is never duplicated in a second folder.

    *app_name* - when provided, used to locate the app package directly
    instead of scanning for a matching module subdirectory.  Pass this when
    the module directory may not yet exist on disk (e.g. freshly created).

    Returns the absolute path to the written JSON file, or ``None`` if export
    was skipped (module directory not found).

    Fields other apps add (``doctype_ext/``) and the attributes their
    properties change belong to their files, not to this DocType's own JSON or
    controller types: they are written to those apps' ``doctype_ext/`` instead.
    """
    export_extensions(dt)
    dt = without_extensions(dt)
    dt_dir = find_doctype_dir(dt, app_name=app_name)
    if not dt_dir:
        log.warning(
            "scaffold.export_skip",
            doctype=dt.name,
            reason=f"module '{dt.module}' not found in apps",
        )
        return None

    dt_dir.mkdir(parents=True, exist_ok=True)

    # JSON - always overwrite with current state.
    # exclude_defaults=True keeps only non-default values so the file stays
    # readable and diffs are meaningful (no noise from False/0/"" defaults).
    json_file = dt_dir / f"{dt.name}.json"
    write_atomic(
        json_file,
        json.dumps(
            dt.model_dump(
                exclude_defaults=True, exclude={"permissions_base", "permissions_outdated"}
            ),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )

    # Controller - create if missing, otherwise only sync the auto-generated type block
    py_file = _controller_file(dt_dir, dt.name)
    if py_file.exists():
        sync_controller_types(py_file, dt.name, [f.model_dump() for f in dt.fields])
    else:
        context = _build_scaffold_context(dt.name, dt.fields, py_file)
        write_atomic(
            py_file,
            render_template("doctype/controller.py.jinja", context),
        )

    # Client script - only create if missing
    js_file = dt_dir / f"{dt.name}.js"
    if not js_file.exists():
        write_atomic(
            js_file,
            render_template("doctype/client_script.js.jinja", {"name": dt.name}),
        )

    log.info("scaffold.exported", doctype=dt.name, path=str(dt_dir))
    return str(json_file.resolve())
