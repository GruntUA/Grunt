import asyncio
import json
from pathlib import Path

import click
from fastapi import HTTPException

from grunt.cli.utils import AliasedGroup, _site_session
from grunt.utils.strings import to_snake_case
lazy from grunt.api.v1.doctype_layers import shown
lazy from grunt.apps.manifest import is_app, read_manifest
lazy from grunt.local import system_context
lazy from grunt.metadata import local_changes, store
lazy from grunt.metadata.doctype import DocType
lazy from grunt.metadata.field import get_registered_fieldtypes
lazy from grunt.metadata.layers import Change
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.metadata.shared_tables import (
    SharedColumnConflict,
    shared_column_conflicts,
    table_of,
)
lazy from grunt.metadata.source_sync import read_source, take_source
lazy from grunt.site.manager import site_manager
lazy from grunt.startup.doctypes import _find_doctype_dirs
lazy from grunt.utils.codegen import (
    build_controller_context,
    render_template,
    sync_controller_types,
)
lazy from grunt.utils.testgen import generate_tests


@click.group("doctype", cls=AliasedGroup, aliases={"apply": "sync"})
def doctype_group():
    """DocType management commands."""
    pass


# Lookup


def _search_dirs() -> list[tuple[Path, str]]:
    """(doctypes dir, owning app): the framework's modules first, then every app."""
    search_dirs: list[tuple[Path, str]] = [(d, "grunt") for d in _find_doctype_dirs()]
    if site_manager.bench_dir:
        for app_dir in sorted((site_manager.bench_dir / "apps").iterdir()):
            if not app_dir.is_dir() or app_dir.name == "grunt":
                continue
            for dt_dir in _app_doctype_dirs(app_dir):
                if dt_dir.is_dir():
                    search_dirs.append((dt_dir, app_dir.name))
    return search_dirs


def _app_doctype_dirs(app_dir: Path) -> list[Path]:
    """The app's ``doctypes`` dirs - those of its modules (``[tool.grunt].modules``,
    what an install registers), then the legacy top-level one."""
    modules = read_manifest(app_dir)["modules"] if is_app(app_dir) else [app_dir.name]
    dirs = [app_dir / module / "doctypes" for module in modules]
    return list(dict.fromkeys([*dirs, app_dir / app_dir.name / "doctypes", app_dir / "doctypes"]))


def _find_doctype_json(name: str) -> tuple[Path, str] | None:
    """The DocType's JSON file on disk and the app that owns it."""
    for dt_dir, app_name in _search_dirs():
        # <Name>.json in apps, <name_snake>.json in the core
        for filename in (f"{name}.json", f"{to_snake_case(name)}.json"):
            candidate = dt_dir / name / filename
            if candidate.exists():
                return candidate, app_name
    return None


def _load_doctype_json(name: str) -> dict:
    found = _find_doctype_json(name)
    if found is None:
        click.echo(f"Error: JSON file for '{name}' not found.", err=True)
        raise SystemExit(1)
    return json.loads(found[0].read_text(encoding="utf-8"))


def _app_doctype_names(app: str | None) -> list[str]:
    """DocType names of one app (or of all apps when app is None), from the JSON on disk."""
    names = set()
    for dt_dir, app_name in _search_dirs():
        if app_name == "grunt" or (app is not None and app_name != app):
            continue
        names.update(p.parent.name for p in dt_dir.glob("*/*.json") if p.stem == p.parent.name)
    return sorted(names)


# sync / list


async def _shared_column_conflicts(dt: DocType, session) -> list[SharedColumnConflict]:
    """Conflicts of *dt* with the other DocTypes on its table - as their files
    define them, so a column changed in several files syncs one by one; one made
    on the site as it is stored."""
    if not dt.has_table:
        return []
    await doctype_registry.load_all(session)
    others = []
    for other in await doctype_registry.list_all():
        if other.name == dt.name or not other.has_table or table_of(other) != table_of(dt):
            continue
        found = _find_doctype_json(other.name)
        others.append(read_source(*found) if found and found[1] == other.app else other)
    return [c for c in shared_column_conflicts([dt, *others]) if dt.name in (c.doctype, c.other)]


async def _sync_one(name: str, session, eng) -> bool:
    """Re-read one DocType's JSON from disk into the database, keeping what the
    site changed. False on a user error."""
    # Track which app owns the file so we can both stamp DocType.app (core
    # doctype JSON never sets it - only the startup path did, until now) and
    # refuse to silently push one app's definition over another's.
    found = _find_doctype_json(name)
    if found is None:
        click.echo(f"Error: JSON file for '{name}' not found.", err=True)
        return False
    json_file, owning_app = found

    dt = read_source(json_file, owning_app)
    if conflicts := await _shared_column_conflicts(dt, session):
        click.echo(
            f"Error: DocType '{name}' defines a column of a shared table differently:", err=True
        )
        for conflict in conflicts:
            click.echo(f"  {conflict}", err=True)
        return False

    existing_data = await store.get_definition(session, dt.name)
    if existing_data is not None:
        existing_app = existing_data.get("app")
        if existing_app and existing_app != owning_app:
            click.echo(
                f"Error: DocType '{name}' belongs to app '{existing_app}', "
                f"but the file found belongs to app '{owning_app}' "
                f"({json_file}). Sync cancelled.",
                err=True,
            )
            return False
        was = await store.get_base(session, dt.name)
        stored = DocType.model_validate(existing_data)
        core = owning_app == "grunt"
        dt, base = take_source(stored, was, dt, check=doctype_registry.validate, core=core)
        await doctype_registry.update(dt, session, eng, sync=True)
        action = "updated"
    else:
        base = store.Base(dt.model_dump(mode="json"), [])
        await doctype_registry.register(dt, session, eng, sync=True)
        action = "registered"
    await store.set_base(session, dt.name, base)
    await session.commit()

    click.echo(f"DocType '{name}' {action} from {json_file.relative_to(json_file.parents[3])}.")
    return True


@doctype_group.command("sync")
@click.argument("names", nargs=-1, metavar="[NAME...]")
@click.option("--app", default=None, help="Sync every DocType of this app")
@click.option("--all", "all_apps", is_flag=True, help="Sync every DocType of every app")
@click.option("--site", default=None, help="Site name")
def doctype_sync(names: tuple[str, ...], app: str | None, all_apps: bool, site: str | None):
    """Sync DocTypes: re-read their JSON from disk, update the database and the table schema.

    \b
    Examples:
      grunt doctype sync Invoice Customer
      grunt doctype sync --app crm
      grunt doctype sync --all
    """
    if names:
        targets = list(names)
    elif app or all_apps:
        targets = _app_doctype_names(app)
        if not targets:
            click.echo("Nothing to sync.")
            return
    else:
        click.echo("Error: give DocType names, --app APP or --all.", err=True)
        raise SystemExit(1)

    async def _run() -> int:
        errors = 0
        async with _site_session(site) as (session, eng):
            # The DocType table itself may lag behind DocType.json (new property
            # columns) when only alembic ran - bring it up to date first.
            await store.ensure_table(session)
            for name in targets:
                if not await _sync_one(name, session, eng):
                    errors += 1
        return errors

    if asyncio.run(_run()):
        raise SystemExit(1)


@doctype_group.command("list")
@click.option("--module", default=None, help="Only DocTypes of this module")
@click.option("--site", default=None, help="Site name")
def doctype_list(module: str | None, site: str | None):
    """List all DocTypes."""

    async def _run():

        async with _site_session(site) as (session, _eng):
            all_dts = await doctype_registry.list_all()
            if module:
                all_dts = [dt for dt in all_dts if dt.module == module]
            if not all_dts:
                click.echo("No DocTypes found.")
                return
            click.echo(f"{'Name':<35} {'Module':<20}")
            click.echo("-" * 55)
            for dt in sorted(all_dts, key=lambda d: d.name):
                click.echo(f"{dt.name:<35} {dt.module:<20}")

    asyncio.run(_run())


# Files on disk: show / export / import / test-gen


_LAYOUT_FIELDTYPES = {"Section", "Column", "Tab"}


@doctype_group.command("show")
@click.argument("name")
def doctype_show(name: str):
    """Show a DocType and its fields (reads the JSON on disk)."""
    dt = _load_doctype_json(name)
    click.echo(f"{dt['name']}  {dt.get('label', '')}".rstrip())
    click.echo(f"Module: {dt.get('module', '')}\n")
    fields = [f for f in dt.get("fields", []) if f["fieldtype"] not in _LAYOUT_FIELDTYPES]
    rows = [
        (
            f["fieldname"],
            f.get("label", ""),
            f["fieldtype"],
            "✓" if f.get("required") else "",
            "✓" if f.get("in_list_view") else "",
        )
        for f in fields
    ]
    header = ("fieldname", "label", "type", "required", "in_list")
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    for row in [header, *rows]:
        click.echo("  ".join(str(v).ljust(w) for v, w in zip(row, widths, strict=True)).rstrip())


@doctype_group.command("diff")
@click.argument("name", required=False)
@click.option("--site", default=None, help="Site name")
def doctype_diff(name: str | None, site: str | None):
    """What the site changed in a DocType (every changed one without NAME)."""

    asyncio.run(_diff(name, site))


async def _diff(name: str | None, site: str | None) -> None:
    async with _site_session(site) as (session, _eng):
        names = [name] if name else sorted(await store.names(session))
        found = 0
        for dt_name in names:
            changes = await _changes(session, dt_name)
            if changes.is_new:
                click.echo(f"{dt_name}: not in any app's files")
            elif changes.changes:
                click.echo(f"{dt_name}:")
                for change in changes.changes:
                    click.echo(f"  {_change_line(change, changes)}")
            else:
                continue
            found += 1
        if not found:
            click.echo("No local changes.")


async def _changes(session, name: str) -> local_changes.LocalChanges:
    try:
        return await local_changes.local_changes(session, name)
    except HTTPException as e:
        raise click.ClickException(str(e.detail)) from e


def _change_line(change: Change, changes: local_changes.LocalChanges) -> str:
    flag = "  (the app changed it too)" if change.path in changes.conflicts else ""
    if change.path in changes.unsure:
        flag += "  (origin unknown)"
    if change.kind == "added":
        return f"+ {change.path}{flag}"
    if change.kind == "removed":
        return f"- {change.path}{flag}"
    return f"~ {change.path}: {shown(change.before)} -> {shown(change.after)}{flag}"


@doctype_group.command("export")
@click.argument("name")
@click.option("-o", "--output", default=None, help="Output file (default: <name>.json)")
@click.option("--to-app", is_flag=True, help="Write the site's changes to the app's files")
@click.option("--only", multiple=True, help="With --to-app: only this change (see `diff`)")
@click.option("--site", default=None, help="Site name (with --to-app)")
def doctype_export(
    name: str, output: str | None, to_app: bool, only: tuple[str, ...], site: str | None
):
    """Export a DocType's metadata to a JSON file (reads the JSON on disk, no server
    needed) - or, with --to-app, what the site changed to the app's files."""
    if to_app:
        if output:
            raise click.UsageError("--to-app writes the app's own files: leave out --output")
        asyncio.run(_write_to_app(name, only, site))
        return
    if only:
        raise click.UsageError("--only needs --to-app")
    dt = _load_doctype_json(name)
    output_file = Path(output or f"{name}.json")
    output_file.write_text(
        json.dumps({"doctype": dt}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    click.echo(f"✓ Exported DocType {name} to {output_file}")
    click.echo(f"  Import: grunt doctype import {output_file}")


async def _write_to_app(name: str, only: tuple[str, ...], site: str | None) -> None:
    async with _site_session(site) as (session, eng):
        changes = await _changes(session, name)
        if not (changes.is_new or changes.changes):
            click.echo("No local changes.")
            return
        try:
            async with system_context(session, eng):
                path = await local_changes.write_to_app(session, name, only or None)
        except HTTPException as e:
            raise click.ClickException(str(e.detail)) from e
        await session.commit()
    click.echo(f"✓ {name} written to {path}")
    click.echo("  Commit the files: `grunt update` stops at uncommitted changes.")


@doctype_group.command("discard")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Don't ask")
@click.option("--site", default=None, help="Site name")
def doctype_discard(name: str, yes: bool, site: str | None):
    """Drop what the site changed in a DocType - back to the app's definition."""

    asyncio.run(_discard(name, yes, site))


async def _discard(name: str, yes: bool, site: str | None) -> None:
    async with _site_session(site) as (session, eng):
        changes = await _changes(session, name)
        if not (changes.is_new or changes.changes):
            click.echo("No local changes.")
            return
        for change in changes.changes:
            click.echo(f"  {_change_line(change, changes)}")
        if not (yes or changes.is_new):
            click.confirm("Drop these changes?", abort=True)
        try:
            async with system_context(session, eng):
                await local_changes.discard(session, name)
        except HTTPException as e:
            raise click.ClickException(str(e.detail)) from e
        await session.commit()
    click.echo(f"✓ {name}: the app's definition is back")


@doctype_group.command("import")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--update", is_flag=True, help="Update the DocType if it already exists")
@click.option("--site", default=None, help="Site name")
def doctype_import(file: Path, update: bool, site: str | None):
    """Import DocType metadata from a JSON file (`grunt doctype export`) into the database."""
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise click.ClickException(f"invalid JSON: {e}") from e

    if "doctype" in data:
        definitions = [data["doctype"]]
    elif "name" in data:
        definitions = [data]
    else:
        raise click.ClickException("the file needs a 'doctype' or 'name' key")
    definitions.extend(data.get("children", []))

    async def _run() -> int:
        errors = 0
        async with _site_session(site) as (session, eng):
            for dt_data in definitions:
                dt_name = dt_data.get("name", "?")
                try:
                    existing = await doctype_registry.get(dt_name)
                    if existing and not update:
                        click.echo(f"  ! {dt_name}: already exists (use --update)")
                        errors += 1
                        continue
                    dt = DocType.model_validate(dt_data)
                    await doctype_registry.update(dt, session, eng)
                    await session.commit()
                    click.echo(f"  ✓ {dt_name}: {'updated' if existing else 'created'}")
                except Exception as e:
                    click.echo(f"  ✗ {dt_name}: {e}")
                    errors += 1
        click.echo(f"\nImported: {len(definitions) - errors}, errors: {errors}")
        return errors

    if asyncio.run(_run()):
        raise SystemExit(1)


@doctype_group.command("test-gen")
@click.argument("name")
@click.option("-o", "--output", default=None, help="Output file (default: stdout)")
def doctype_test_gen(name: str, output: str | None):
    """Generate pytest tests for a DocType's REST API from its metadata.

    The tests expect `client` and `auth_headers` fixtures in the app's conftest.py.
    """
    content = generate_tests(_load_doctype_json(name))
    if not output:
        click.echo(content, nl=False)
        return
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    click.echo(f"✓ Tests written to {output}")
    click.echo(f"  Run: pytest {output} -v")


# Code generation: scaffold / sync-types


def _pick_app(apps_dir: Path) -> Path:
    """The only app in the bench, or the one the user picks."""
    app_dirs = sorted(
        d
        for d in apps_dir.iterdir()
        if d.is_dir() and not d.name.startswith(".") and d.name != "grunt"
    )
    if not app_dirs:
        click.echo(f"Error: no apps in {apps_dir}.", err=True)
        raise SystemExit(1)
    if len(app_dirs) == 1:
        return app_dirs[0]
    click.echo("Choose the app:")
    for i, d in enumerate(app_dirs, 1):
        click.echo(f"  {i}. {d.name}")
    return app_dirs[click.prompt("Number", type=click.IntRange(1, len(app_dirs))) - 1]


def _write_controller(json_file: Path, name: str) -> Path:
    fields = json.loads(json_file.read_text(encoding="utf-8")).get("fields", [])
    py_file = _controller_file(json_file) or json_file.parent / f"{name}.py"
    py_file.write_text(
        render_template(
            "doctype/controller.py.jinja", build_controller_context(name, fields, py_file)
        )
    )
    return py_file


@doctype_group.command("scaffold")
@click.argument("name")
@click.option("--app", default=None, help="App to place the DocType in (default: ask)")
@click.option("--module", default=None, help="Module package inside the app (default: the app's)")
@click.option("--label", default=None, help="Label shown in the UI (default: NAME)")
@click.option("--singleton", is_flag=True, help="One record per site (settings)")
@click.option("--child", is_flag=True, help="A child DocType - the rows of a Table field")
@click.option(
    "--create-module", is_flag=True, help="Create the module package if it does not exist yet"
)
@click.option(
    "--field",
    "fields",
    multiple=True,
    metavar="NAME:TYPE[:LABEL]",
    help="A field, repeatable (e.g. --field 'port:Int:Port'); replaces the default 'name'",
)
@click.option("--force", is_flag=True, help="Overwrite existing files")
@click.option(
    "--py-only", is_flag=True, help="Only regenerate the controller of an existing DocType"
)
def doctype_scaffold(
    name: str,
    app: str | None,
    module: str | None,
    label: str | None,
    singleton: bool,
    child: bool,
    create_module: bool,
    fields: tuple[str, ...],
    force: bool,
    py_only: bool,
):
    """Create a new DocType from templates.

    Generates the folder structure:
        apps/{app}/{module}/doctypes/{Name}/
            ├── {Name}.json          # DocType metadata
            ├── {Name}.py            # controller with auto-generated types
            ├── {Name}.js            # client script
            └── __init__.py
    """

    if not name or name[0].islower():
        click.echo("Error: the DocType name must start with an uppercase letter.", err=True)
        raise SystemExit(1)

    if singleton and child:
        click.echo("Error: a DocType cannot be both --singleton and --child.", err=True)
        raise SystemExit(1)

    field_defs = [_parse_field(spec) for spec in fields]

    if py_only:
        found = _find_doctype_json(name)
        if found is None:
            click.echo(f"Error: DocType '{name}' not found.", err=True)
            raise SystemExit(1)
        click.echo(f"✓ Controller regenerated: {_write_controller(found[0], name)}")
        return

    apps_dir = site_manager.bench_dir / "apps"
    app_path = apps_dir / app if app else _pick_app(apps_dir)
    if not app_path.is_dir():
        click.echo(f"Error: app '{app}' not found at {app_path}.", err=True)
        raise SystemExit(1)

    # Modules live inside the app's package: apps/{app}/{app}/{module}.
    package = app_path / app_path.name
    module_path = package if module in (None, "", app_path.name) else package / module
    if not module_path.is_dir():
        if not create_module:
            click.echo(
                f"Error: module package {module_path} not found"
                " (pass --create-module to create it).",
                err=True,
            )
            raise SystemExit(1)
        _create_module_package(module_path)
        click.echo(f"✓ Created module package {module_path}")
    listed = module_path.relative_to(app_path).as_posix()
    if is_app(app_path) and listed not in read_manifest(app_path)["modules"]:
        click.echo(
            f'Warning: add "{listed}" to [tool.grunt].modules in {app_path.name}/pyproject.toml'
            " - an install registers DocTypes of the listed modules only.",
            err=True,
        )

    doctype_dir = module_path / "doctypes" / name
    if doctype_dir.exists() and not force:
        click.echo(
            f"Error: folder {doctype_dir} already exists. Use --force to overwrite.",
            err=True,
        )
        raise SystemExit(1)

    doctype_dir.mkdir(parents=True, exist_ok=True)

    # 1. JSON metadata
    json_content: dict = {
        "name": name,
        "label": label or name,
        "module": module_path.name,
        "doctype": "DocType",
    }
    if singleton:
        json_content["is_singleton"] = True
    if child:
        json_content["is_child"] = True
    # A singleton's one record is named after the DocType - no 'name' field.
    default_fields = (
        []
        if singleton
        else [{"fieldname": "name", "label": "Name", "fieldtype": "Data", "required": True}]
    )
    json_content["fields"] = field_defs or default_fields
    json_file = doctype_dir / f"{name}.json"
    json_file.write_text(json.dumps(json_content, ensure_ascii=False, indent=2) + "\n")

    # 2. Python controller via Jinja template
    _write_controller(json_file, name)

    # 3. JS client script via Jinja template
    js_file = doctype_dir / f"{name}.js"
    js_file.write_text(render_template("doctype/client_script.js.jinja", {"name": name}))

    # 4. __init__.py
    (doctype_dir / "__init__.py").write_text("")

    try:
        rel_path = doctype_dir.relative_to(Path.cwd())
    except ValueError:
        rel_path = doctype_dir

    click.echo(f"✓ Created DocType '{name}' in {rel_path}")
    click.echo(f"  ├── {name}.json")
    click.echo(f"  ├── {name}.py  (controller with auto-generated types)")
    click.echo(f"  ├── {name}.js  (client script)")
    click.echo("  └── __init__.py")
    click.echo()
    click.echo("Next steps:")
    click.echo(f"1. Edit {name}.json to {'refine' if field_defs else 'define'} the fields")
    click.echo(f"2. Run: grunt doctype sync-types {name} --app {app_path.name}")
    click.echo(f"3. Run: grunt doctype sync {name}")


def _create_module_package(module_path: Path) -> None:
    """``{module}/__init__.py`` and ``{module}/doctypes/__init__.py`` of a new module."""
    (module_path / "doctypes").mkdir(parents=True, exist_ok=True)
    for init in (module_path / "__init__.py", module_path / "doctypes" / "__init__.py"):
        if not init.exists():
            init.write_text("")


def _parse_field(spec: str) -> dict:
    """``name:Type[:Label]`` of ``--field`` -> a DocField dict (label: from the name)."""
    parts = spec.split(":", 2)
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise click.BadParameter(f"'{spec}': expected NAME:TYPE[:LABEL]", param_hint="--field")
    fieldname, fieldtype = parts[0].strip(), parts[1].strip()
    if not fieldname.isidentifier() or fieldname != fieldname.lower():
        raise click.BadParameter(
            f"'{fieldname}': a field name is lower snake_case", param_hint="--field"
        )
    known = get_registered_fieldtypes()
    if fieldtype not in known:
        raise click.BadParameter(
            f"'{fieldtype}': unknown field type (one of: {', '.join(sorted(known))})",
            param_hint="--field",
        )
    label = parts[2].strip() if len(parts) > 2 else ""
    return {
        "fieldname": fieldname,
        "label": label or fieldname.replace("_", " ").capitalize(),
        "fieldtype": fieldtype,
    }


def _controller_file(json_file: Path) -> Path | None:
    """The DocType's controller: <Name>.py in apps, <name_snake>.py in the core."""
    for candidate in (json_file.stem, to_snake_case(json_file.stem)):
        py_file = json_file.parent / f"{candidate}.py"
        if py_file.exists():
            return py_file
    return None


@doctype_group.command("sync-types")
@click.argument("name", required=False)
@click.option("--app", required=True, help="App folder containing the DocType")
@click.option("--all", "all_doctypes", is_flag=True, help="Update all DocTypes in the app")
def doctype_sync_types(name: str | None, app: str, all_doctypes: bool):
    """Update the auto-generated types in the controller from the JSON metadata.

    Replaces only the block between:
        # begin: auto-generated types
        # end: auto-generated types
    The rest of the controller code is left untouched.

    \b
    Examples:
      grunt doctype sync-types Invoice --app crm
      grunt doctype sync-types --all --app crm
    """

    app_path = site_manager.bench_dir / "apps" / app
    # DocTypes live in the app's modules: apps/<app>/<module>/doctypes/<Name>/
    # (the framework's own one level deeper: apps/grunt/grunt/<module>/doctypes/).
    json_files = sorted(
        [*app_path.glob("*/doctypes/*/*.json"), *app_path.glob("*/*/doctypes/*/*.json")]
    )

    if all_doctypes:
        updated = 0
        skipped = 0
        for json_file in json_files:
            dt_name = json_file.stem
            py_file = _controller_file(json_file)
            if py_file is None:
                continue
            try:
                fields = json.loads(json_file.read_text()).get("fields", [])
                changed = sync_controller_types(py_file, dt_name, fields)
                if changed:
                    click.echo(f"  ✓ {dt_name}")
                    updated += 1
                else:
                    skipped += 1
            except Exception as exc:
                click.echo(f"  ! {dt_name}: {exc}", err=True)
        click.echo(f"\nUpdated: {updated}, unchanged: {skipped}")
        return

    if not name:
        click.echo("Error: give a DocType name or --all.", err=True)
        raise SystemExit(1)
    json_file = next((f for f in json_files if f.stem == name and f.parent.name == name), None)
    if json_file is None:
        click.echo(f"Error: DocType {name} not found in {app_path}/*/doctypes/.", err=True)
        raise SystemExit(1)
    py_file = _controller_file(json_file) or json_file.parent / f"{name}.py"
    if not py_file.exists():
        click.echo(f"Error: {py_file} not found.", err=True)
        raise SystemExit(1)

    fields = json.loads(json_file.read_text()).get("fields", [])
    changed = sync_controller_types(py_file, name, fields)
    if changed:
        click.echo(f"✓ Types updated: {py_file}")
    else:
        click.echo(f"Unchanged: {py_file}")
