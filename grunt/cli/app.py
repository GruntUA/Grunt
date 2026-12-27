import asyncio
import json
import re
import shutil
import subprocess
from dataclasses import replace
from datetime import datetime
from pathlib import Path
lazy import tarfile

import click
from sqlalchemy import func, select

from grunt.db.api import db
from grunt.local import system_context
lazy from grunt.api import typegen
lazy from grunt.apps.conflicts import DoctypeConflictError, doctype_conflicts, ensure_no_conflicts
lazy from grunt.apps.deps import (
    install_app_packages,
    installed_versions,
    uninstall_app_package,
    version_changes,
)
lazy from grunt.apps.manifest import is_app, module_names, read_manifest
lazy from grunt.apps.required import (
    CORE_APP,
    DependencyCycleError,
    MissingAppError,
    clone_missing,
    dependents,
    with_dependencies,
)
lazy from grunt.db.dialects import dialect_for
lazy from grunt.db.dialects.archive import DEFAULT_COMPRESSION_LEVEL, zstd_options
lazy from grunt.db.schema import column_drops, read_actual
lazy from grunt.db.schema.apply import apply as apply_schema
lazy from grunt.document.api import documents
lazy from grunt.fixtures import fixture_files
lazy from grunt.metadata import store
lazy from grunt.metadata.compiler import SA_METADATA, compile_doctype_to_table
lazy from grunt.metadata.doctype import DocType
lazy from grunt.metadata.extensions import extensions_for_site, revert_properties
lazy from grunt.metadata.field import is_physical_fieldtype
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.naming.rules import RULE_DOCTYPE
lazy from grunt.naming.service import NAMING_SERIES, series_options
lazy from grunt.site.manager import current_site, site_manager
lazy from grunt.startup.app_install import sync_installed_apps
lazy from grunt.startup.doctypes import load_core_doctypes
lazy from grunt.utils.app_helpers import load_app_hook_module
lazy from grunt.utils.app_parts import AppPartError, add_api, add_file_source, add_frontend
lazy from grunt.utils.boilerplate import make_boilerplate


@click.group("app")
def app_group():
    """Manage installed apps."""
    pass


@app_group.command("create")
@click.argument("name")
@click.option("--title", default=None, help="Title in the app list (default: from NAME)")
@click.option("--description", default=None, help="One-line description")
@click.option("--author", default=None, help="Author (default: git config user.name)")
@click.option("--email", default=None, help="Author email (default: git config user.email)")
@click.option("--icon", default=None, help="Lucide icon name (default: package)")
@click.option("--module", default=None, help="Python package inside the app (default: NAME)")
@click.option(
    "--depends-on",
    multiple=True,
    help="An app this one needs (repeat or comma-separate)",
)
@click.option(
    "--required-grunt",
    default=None,
    help="Framework versions it runs on, e.g. '>=0.27' (default: >= this major.minor; '' - any)",
)
@click.option("--no-git", is_flag=True, default=False, help="Do not initialize a git repository")
@click.option(
    "--dest",
    default=None,
    help="Directory to create the app in (default: bench_dir/apps/)",
)
@click.option(
    "--yes",
    "-y",
    "assume_yes",
    is_flag=True,
    default=False,
    help="Ask nothing: defaults for what the flags leave out (also without a terminal)",
)
def create_app(
    name: str,
    title: str | None,
    description: str | None,
    author: str | None,
    email: str | None,
    icon: str | None,
    module: str | None,
    depends_on: tuple[str, ...],
    required_grunt: str | None,
    no_git: bool,
    dest: str | None,
    assume_yes: bool,
):
    """Create a new Grunt app (scaffold).

    NAME is the app name (snake_case), e.g. my_crm. Every question has a flag;
    without a terminal or with --yes nothing is asked.
    """

    dest_path = Path(dest) if dest else site_manager.bench_dir / "apps"
    dest_path.mkdir(parents=True, exist_ok=True)
    make_boilerplate(
        dest_path,
        name,
        no_git=no_git,
        title=title,
        description=description,
        author=author,
        email=email,
        icon=icon,
        module=module,
        depends_on=list(depends_on),
        required_grunt=required_grunt,
        assume_yes=assume_yes,
    )


# Parts of an existing app: `grunt app add <part> --app <name>`


@app_group.group("add")
def app_add_group():
    """Add a part to an existing app (frontend, api, file-source)."""
    pass


def _app_dir(app: str) -> Path:
    app_dir = site_manager.bench_dir / "apps" / app
    if not is_app(app_dir):
        raise click.BadParameter(f"'{app}' is not an app in {app_dir.parent}", param_hint="--app")
    return app_dir


def _report(paths: list[Path], app_dir: Path) -> None:
    if not paths:
        click.echo("Nothing to do: already there.")
    for path in paths:
        click.echo(f"✓ {path.relative_to(app_dir.parent)}")


_app_option = click.option("--app", required=True, help="App folder in apps/")
_force_option = click.option("--force", is_flag=True, help="Overwrite existing files")


@app_add_group.command("frontend")
@_app_option
@_force_option
def app_add_frontend(app: str, force: bool):
    """tsconfig.json for the app's desk/ and file_sources/ (replaces jsconfig.json)."""
    app_dir = _app_dir(app)
    _report(add_frontend(app_dir, force=force), app_dir)


@app_add_group.command("api")
@_app_option
@_force_option
def app_add_api(app: str, force: bool):
    """<module>/api.py with an example whitelisted method."""
    app_dir = _app_dir(app)
    try:
        _report([add_api(app_dir, force=force)], app_dir)
    except AppPartError as e:
        raise click.ClickException(str(e)) from e


@app_add_group.command("file-source")
@click.argument("name")
@_app_option
@click.option("--label", required=True, help="Menu item and dialog title (a message id)")
@click.option("--icon", default="file-plus", show_default=True, help="Lucide icon name")
@click.option("--wide", is_flag=True, help="A wide dialog (previews, settings)")
@_force_option
def app_add_file_source(name: str, app: str, label: str, icon: str, wide: bool, force: bool):
    """A way to add a file: file_sources/NAME.ts + its dialog desk/<Name>Dialog.vue
    (and its spec, run by `grunt test <app>`).

    NAME is snake_case, e.g. scanner. The source shows up in every «add a file»
    menu of the sites the app is installed on.
    """
    app_dir = _app_dir(app)
    try:
        paths = add_file_source(app_dir, name, label, icon=icon, wide=wide, force=force)
    except AppPartError as e:
        raise click.ClickException(str(e)) from e
    _report(paths, app_dir)


async def _do_install(name: str, site: str | None = None) -> None:
    """Встановлює додаток: реєструє в grunt.site, завантажує DocTypes, fixtures, after_install."""

    _sites = site_manager.get_sites()
    target_site = site or (_sites[0] if _sites else None)
    if target_site is None:
        raise SystemExit("Error: site not found.")

    app_dir = site_manager.bench_dir / "apps" / name
    if not app_dir.is_dir():
        raise SystemExit(f"Error: directory '{app_dir}' does not exist.")
    if not is_app(app_dir):
        raise SystemExit(f"Error: '{app_dir / 'pyproject.toml'}' has no [tool.grunt] section.")

    app_meta = read_manifest(app_dir)

    # Реєструємо в grunt.site
    site_file = site_manager.sites_dir / target_site / "grunt.site"
    site_text = site_file.read_text()
    site_config = json.loads(site_text)
    installed = site_config.get("installed_apps", [])
    # Before the site file names the app: a DocType name taken by the core or
    # another app of the site refuses the install.
    apps_dir = site_manager.bench_dir / "apps"
    together = with_dependencies(apps_dir, [*installed, name])
    ensure_no_conflicts(doctype_conflicts(apps_dir, together))
    if name not in installed:
        installed.append(name)
        site_config["installed_apps"] = installed
        site_file.write_text(json.dumps(site_config, ensure_ascii=False, indent=2))

    # Завантажуємо DocTypes, fixtures, workspace, after_install
    token = current_site.set(target_site)
    try:
        eng = site_manager.get_engine(target_site)
        maker = site_manager.get_session_maker(target_site)

        async with eng.begin() as conn:
            await conn.run_sync(SA_METADATA.create_all)

        async with maker() as session:
            # New app: seed its core DocTypes into the DocType table so the
            # server can lazy-load them without ever touching the JSON files
            # again (sync_db=True - same as `grunt migrate`).
            await load_core_doctypes(
                session, sync_db=True, extensions=extensions_for_site(target_site)
            )
            await doctype_registry.load_all(session)
            async with system_context(session, eng):
                await sync_installed_apps(session, target_site)
            await session.commit()
    except DoctypeConflictError:
        # A DocType the site itself stores (nothing was committed).
        site_file.write_text(site_text)
        raise
    finally:
        current_site.reset(token)

    title = app_meta["title"]
    print(f"✓ App {title} installed on site {target_site}")
    print(f"  Apps: {', '.join(site_manager.get_installed_apps(target_site))}")


def _apps_dir() -> Path:

    return site_manager.bench_dir / "apps"


@app_group.command("deps")
@click.argument("names", nargs=-1)
def app_deps(names: tuple[str, ...]):
    """Fetch the apps bench apps depend on, then install their Python dependencies.

    Clones the missing ``depends_on`` apps (from their ``url``), then installs
    apps/<app>/pyproject.toml packages. Without arguments, all apps. Runs after
    the framework's `uv sync` (so `grunt update` brings new dependencies in).
    Newer versions come as raised lower bounds in the apps' pyproject.toml (the
    weekly pull request of .github/workflows/deps.yml).
    """

    try:
        cloned = clone_missing(_apps_dir(), list(names) or None)
    except subprocess.CalledProcessError as e:
        raise click.ClickException(f"git clone failed: {' '.join(map(str, e.cmd))}") from e
    if cloned:
        click.echo(f"Cloned dependencies: {', '.join(cloned)}")
    before = installed_versions()
    installed = install_app_packages(_apps_dir(), [*names, *cloned] if names else None)
    click.echo(f"App dependencies: {', '.join(installed) or 'no apps with pyproject.toml'}")
    changes = version_changes(before, installed_versions())
    for line in changes:
        click.echo(f"  {line}")
    if installed and not changes:
        click.echo("  no package versions changed")


@app_group.command("install")
@click.argument("name")
@click.option("--site", default=None, help="Site name")
def app_install(name: str, site: str | None):
    """Install an app (and the apps it depends_on) and register its workspace right away."""

    cloned = clone_missing(_apps_dir(), [name])
    if cloned:
        click.echo(f"Cloned dependencies: {', '.join(cloned)}")
    before = installed_versions()
    install_app_packages(_apps_dir(), [name, *cloned])  # their Python dependencies first
    for line in version_changes(before, installed_versions()):
        click.echo(f"  {line}")
    try:
        asyncio.run(_do_install(name, site))
    except (MissingAppError, DependencyCycleError, DoctypeConflictError) as e:
        raise click.ClickException(str(e)) from e


async def _plan_app_uninstall(session, app_doctypes: list) -> list:
    """Compile each app DocType's table and count its rows.

    Returns ``[(doctype_name, table, row_count | None)]`` - count is None
    when the table doesn't exist (or can't be counted), used later to skip
    the DROP TABLE step for it.
    """

    plan = []
    for dt in app_doctypes:
        table = compile_doctype_to_table(dt)
        try:
            cnt = (await session.execute(select(func.count()).select_from(table))).scalar() or 0
        except Exception:
            cnt = None
        plan.append((dt.name, table, cnt))
    return plan


def _print_uninstall_plan(
    target_site: str,
    plan: list,
    *,
    name: str,
    has_workspace: bool,
    has_installed_row: bool,
    contributed_rows: int = 0,
    ext_fields: list | None = None,
    shipped: list | None = None,
) -> None:
    click.echo(f"Site: {target_site}. Will be removed:")
    for dt_name, table, cnt in plan:
        rows = "no table" if cnt is None else f"{cnt} rows"
        click.echo(f"  • DocType {dt_name} ({getattr(table, 'name', '?')}: {rows})")
    if has_workspace:
        click.echo(f"  • Workspace '{name}' with its menu items")
    if contributed_rows:
        click.echo(f"  • {contributed_rows} menu rows it added to other apps' menus")
    for dt, fields in ext_fields or []:
        if fields:
            names = ", ".join(f.fieldname for f in fields)
            click.echo(f"  • Fields it added to DocType {dt.name}: {names}")
        changed = [f.fieldname for f in dt.fields if name in (f.ext_base or {})]
        if changed:
            click.echo(f"  • Its changes to DocType {dt.name} fields: {', '.join(changed)}")
    for doctype, record in shipped or []:
        click.echo(f"  • {doctype} '{record}' it shipped")
    if has_installed_row:
        click.echo(f"  • GruntInstalledApp record '{name}'")


async def _run_before_uninstall_hook(session, target_site: str, name: str) -> None:
    """Call apps/<name>/install.py:before_uninstall(session, site), if defined."""

    install_mod = load_app_hook_module(site_manager.bench_dir / "apps" / name, name)
    if install_mod is not None and hasattr(install_mod, "before_uninstall"):
        await install_mod.before_uninstall(session, target_site)


async def _delete_naming_series_counters(session, app_doctypes: list) -> None:
    """Clear NamingSeries prefix counters derived from this app's doctypes - their
    autoname, ``naming_series`` options and Document Naming Rules - and the rules."""

    ns_dt = await doctype_registry.get_meta("NamingSeries")
    if ns_dt is None:
        raise SystemExit("Error: DocType 'NamingSeries' not found.")
    ns_table = ns_dt.table
    rule_dt = await doctype_registry.get_meta(RULE_DOCTYPE)
    names = [dt.name for dt in app_doctypes]
    rules = (
        await db.get_all(
            RULE_DOCTYPE,
            filters={"document_type__in": names},
            fields=["name", "autoname"],
            limit=None,
        )
        if rule_dt is not None and names
        else []
    )
    patterns: list[str] = [r.autoname or "" for r in rules]
    for dt in app_doctypes:
        autoname = (dt.autoname or "").strip().removeprefix("format:")
        patterns.extend(series_options(dt) if autoname == NAMING_SERIES else [autoname])
    for pattern in patterns:
        if not pattern or pattern.startswith("field:") or pattern in ("hash", "prompt"):
            continue
        # The literal head, up to the first token (.YYYY., .####, {field}).
        head = re.split(r"[.{]", pattern.strip(), maxsplit=1)[0]
        if head:
            await session.execute(ns_table.delete().where(ns_table.c.prefix.like(f"{head}%")))
    if rules:
        await db.delete(RULE_DOCTYPE, {"document_type__in": names})


_MENU_CHILDREN = ("WorkspaceSidebarItem", "WorkspaceSection")


async def _delete_workspace_and_registration(
    *, name: str, has_workspace: bool, has_installed_row: bool
) -> None:

    # Sections and items the app contributed to other apps' menus (source_app).
    for child in _MENU_CHILDREN:
        await db.delete(child, {"source_app": name})
    if has_workspace:
        await db.delete("WorkspaceSidebarItem", {"parent_name": name})
        await documents.delete_doc("AppMenu", name)
    if has_installed_row:
        await documents.delete_doc("GruntInstalledApp", name)


def _extension_fields(name: str, doctypes: list, skip: set[str]) -> list:
    """``[(doctype, [fields])]`` - fields *name* added to other DocTypes
    (``doctype_ext/``), and those DocTypes where it only changed properties
    (with no fields of its own there)."""
    found = []
    for dt in doctypes:
        mine = [f for f in dt.fields if f.source_app == name]
        changed = any(name in (f.ext_base or {}) for f in dt.fields)
        if (mine or changed) and dt.name not in skip:
            found.append((dt, mine))
    return found


async def _shipped_records(name: str, app_dir: Path, skip: set[str]) -> list[tuple[str, str]]:
    """``[(doctype, name)]`` of the records the app shipped into other apps' (or
    core) DocTypes that have ``standard_records`` - Pages, Reports, Print
    Formats, ...: its standard records (``app`` = it) and its fixture records.

    Its own DocTypes are skipped - their tables are dropped anyway.
    """
    doctypes = {
        dt.name: dt
        for dt in await doctype_registry.list_all()
        if dt.standard_records and dt.name not in skip
    }
    found: list[tuple[str, str]] = []
    for doctype in sorted(doctypes):
        rows = await db.get_all(doctype, filters={"app": name}, fields=["name"], limit=None)
        found += [(doctype, str(r.name)) for r in rows]
    if app_dir.is_dir():
        for module in read_manifest(app_dir)["modules"]:
            for fx_file in fixture_files(app_dir / module / "fixtures"):
                try:
                    fx = json.loads(fx_file.read_text())
                except OSError, ValueError:
                    continue
                if fx.get("doctype") not in doctypes:
                    continue
                for rec in fx.get("records", []):
                    if not isinstance(rec, dict):
                        continue
                    key = (fx["doctype"], str(rec.get("name") or ""))
                    if key[1] and key not in found and await documents.exists(*key):
                        found.append(key)
    return found


async def _delete_shipped_records(records: list[tuple[str, str]]) -> None:
    """Delete them with their child rows, without lifecycle hooks: in developer
    mode deleting a standard record also deletes its folder in the app's files
    (``standard_records.sync_files``) - the app's source must stay."""
    for doctype, record in records:
        meta = await doctype_registry.get_meta(doctype)
        for field in meta.doc.fields if meta else []:
            if field.fieldtype == "Table" and field.options:
                await db.delete(field.options, {"parent_name": record, "parent_doctype": doctype})
        await db.delete(doctype, {"name": record})


async def _strip_extension_fields(session, eng, ext_fields: list, name: str = "") -> None:
    """Take the fields and properties of the app *name* out of other DocTypes -
    out of their ``base`` too, or they would look removed by the site."""

    def strip(dt: DocType, drop: set[str]) -> DocType:
        stripped = dt.model_copy(deep=True)
        stripped.fields = [
            revert_properties(f, name) if name else f
            for f in stripped.fields
            if f.fieldname not in drop
        ]
        return stripped

    for dt, fields in ext_fields:
        # sync: DocTypes on one table differ until the last of them is restored.
        restored = strip(dt, {f.fieldname for f in fields})
        await doctype_registry.update(restored, session, eng, sync=True)
    # Every base: the site may have removed the app's field from the DocType itself.
    for doctype in sorted(await store.names(session)) if name else []:
        if base := await store.get_base(session, doctype):
            was = DocType.model_validate(base.definition)
            if was.app == name:
                continue
            now = strip(was, {f.fieldname for f in was.fields if f.source_app == name})
            if now != was:
                definition = now.model_dump(mode="json")
                await store.set_base(session, doctype, replace(base, definition=definition))


async def _drop_extension_columns(eng, ext_fields: list) -> None:
    """DROP COLUMN for the removed extension fields (their indexes first - see
    :func:`grunt.db.schema.column_drops`). A failure is reported, not fatal: the
    field is already gone from the DocType, only its data stays."""
    for dt, fields in ext_fields:
        table = compile_doctype_to_table(dt)  # cached Table may already lack the columns
        names = [f.fieldname for f in fields if is_physical_fieldtype(f.fieldtype)]

        def _drop(conn, table=table, names=names) -> list[str]:
            actual = read_actual(conn, table.name)
            if actual is None:
                return []
            failed = []
            for change in column_drops(table, actual, names):
                try:
                    with conn.begin_nested():
                        apply_schema(conn, dialect_for(conn), [change])
                except Exception as e:  # reported, the rest still go
                    failed.append(f"{table.name}.{change.name} not dropped: {e}")
            return failed

        async with eng.begin() as conn:
            for message in await conn.run_sync(_drop):
                click.echo(f"  ! {message}", err=True)


async def _drop_app_tables(eng, plan: list) -> None:
    """DROP TABLE for each planned table, on a separate connection/transaction.

    Run after the main session commits - doing DDL on the same SQLite
    connection while it still holds the delete transaction's lock fails.
    """
    async with eng.begin() as conn:
        for _dt_name, table, cnt in plan:
            if cnt is not None:
                await conn.run_sync(lambda sync_conn, t=table: t.drop(sync_conn, checkfirst=True))


async def _do_uninstall(
    name: str,
    site: str | None = None,
    *,
    keep_data: bool = False,
    assume_yes: bool = False,
    vacuum: bool = False,
) -> None:
    """Видаляє додаток із сайту разом із його даними в БД.

    Очищає: таблиці даних DocType'ів додатку, їх записи в метаданих,
    workspace (AppMenu + sidebar items), лічильники NamingSeries та запис
    GruntInstalledApp. З ``keep_data=True`` лише знімає реєстрацію в
    grunt.site, не торкаючись БД.
    """

    _sites = site_manager.get_sites()
    target_site = site or (_sites[0] if _sites else None)
    if target_site is None:
        raise SystemExit("Error: site not found.")
    if name == "grunt":
        raise SystemExit("Error: the base grunt app cannot be removed.")

    site_file = site_manager.sites_dir / target_site / "grunt.site"
    site_config = json.loads(site_file.read_text())
    installed: list[str] = site_config.get("installed_apps", [])
    is_registered = name in installed

    def _unregister() -> None:
        if name in installed:
            installed.remove(name)
            site_config["installed_apps"] = installed
            site_file.write_text(json.dumps(site_config, ensure_ascii=False, indent=2))

    if keep_data:
        if not is_registered:
            raise SystemExit(f"Error: app '{name}' is not installed.")
        _unregister()
        click.echo(f"✓ App '{name}' removed from site {target_site} (data kept)")
        click.echo(f"  Apps: {', '.join(installed)}")
        return

    # Модулі додатку - з маніфесту; якщо директорії вже немає, це [name]
    app_modules = module_names(read_manifest(site_manager.bench_dir / "apps" / name)["modules"])

    token = current_site.set(target_site)
    try:
        eng = site_manager.get_engine(target_site)
        maker = site_manager.get_session_maker(target_site)
        plan: list = []
        ext_fields: list = []

        async with maker() as session:
            # Uninstalling: the app's DocTypes already exist in
            # the DocType table from when it was installed - hydrate from
            # there, no need to re-parse its JSON files.
            await doctype_registry.load_all(session)

            # Ownership by `app`: a module name alone may be shared by
            # another installed app, whose tables must not be dropped.
            app_doctypes = [
                dt
                for dt in await doctype_registry.list_all()
                if dt.app == name and dt.module in app_modules
            ]

            async with system_context(session, eng):
                has_installed_row = bool(
                    await documents.exists("GruntInstalledApp", {"name": name})
                )
                has_workspace = bool(await documents.exists("AppMenu", {"name": name}))
                contributed_rows = sum(
                    [await db.count(c, {"source_app": name}) for c in _MENU_CHILDREN]
                )
                ext_fields = _extension_fields(
                    name,
                    await doctype_registry.list_all(),
                    skip={dt.name for dt in app_doctypes},
                )
                shipped = await _shipped_records(
                    name,
                    site_manager.bench_dir / "apps" / name,
                    skip={dt.name for dt in app_doctypes},
                )

                if not (
                    is_registered
                    or app_doctypes
                    or has_installed_row
                    or has_workspace
                    or contributed_rows
                    or ext_fields
                    or shipped
                ):
                    raise SystemExit(
                        f"Error: app '{name}' is not installed and has no traces in the database."
                    )

                plan = await _plan_app_uninstall(session, app_doctypes)
                _print_uninstall_plan(
                    target_site,
                    plan,
                    name=name,
                    has_workspace=has_workspace,
                    has_installed_row=has_installed_row,
                    contributed_rows=contributed_rows,
                    ext_fields=ext_fields,
                    shipped=shipped,
                )

                if not assume_yes and not click.confirm(
                    "Continue? The data will be lost permanently"
                ):
                    raise SystemExit("Cancelled.")

                await _run_before_uninstall_hook(session, target_site, name)
                await _delete_naming_series_counters(session, app_doctypes)
                await _delete_workspace_and_registration(
                    name=name,
                    has_workspace=has_workspace,
                    has_installed_row=has_installed_row,
                )

                for dt in app_doctypes:
                    await doctype_registry.delete(dt.name, session)
                await _strip_extension_fields(session, eng, ext_fields, name)
                await _delete_shipped_records(shipped)

            await session.commit()

        # DDL після коміту, окремим з'єднанням - інакше SQLite тримає lock
        await _drop_app_tables(eng, plan)
        await _drop_extension_columns(eng, ext_fields)

        if vacuum and (vacuum_sql := dialect_for(eng).vacuum_sql):
            # VACUUM не має SQLAlchemy-еквівалента і вимагає autocommit
            async with eng.connect() as conn:
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.exec_driver_sql(vacuum_sql)
    finally:
        current_site.reset(token)

    _unregister()
    click.echo(f"✓ App '{name}' removed from site {target_site}, data cleared")
    click.echo(f"  Apps: {', '.join(installed)}")


@app_group.command("uninstall")
@click.argument("name")
@click.option("--site", default=None, help="Site name")
@click.option(
    "--keep-data",
    is_flag=True,
    default=False,
    help="Only unregister the app, keep its data in the database",
)
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False, help="No confirmation")
@click.option(
    "--vacuum",
    is_flag=True,
    default=False,
    help="Compact the database file after cleanup (SQLite only)",
)
def app_uninstall(name: str, site: str | None, keep_data: bool, assume_yes: bool, vacuum: bool):
    """Remove an app from the site and clear its data in the database."""
    asyncio.run(
        _do_uninstall(name, site, keep_data=keep_data, assume_yes=assume_yes, vacuum=vacuum)
    )


# Regenerable by `grunt app get`/`uv sync`/`npm install` - not worth archiving.
_ARCHIVE_SKIP = {".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", "dist"}


def _archive_path(name: str) -> Path:
    """archive/apps/<name>-<date>.tar.zst in the bench, unused (time added on a clash)."""

    now = datetime.now()
    base = site_manager.bench_dir / "archive" / "apps"
    target = base / f"{name}-{now:%Y-%m-%d}.tar.zst"
    if target.exists():
        target = base / f"{name}-{now:%Y-%m-%d-%H%M%S}.tar.zst"
    return target


def _archive_app(app_dir: Path, target: Path) -> None:
    """Pack *app_dir* into a zstd tarball (unpacks to <name>/)."""

    def _skip(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        return None if Path(info.name).name in _ARCHIVE_SKIP else info

    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    with tarfile.open(partial, "w:zst", options=zstd_options(DEFAULT_COMPRESSION_LEVEL)) as tar:
        tar.add(app_dir, arcname=app_dir.name, filter=_skip)
    partial.rename(target)


@app_group.command("remove")
@click.argument("name")
@click.option(
    "--no-archive",
    is_flag=True,
    default=False,
    help="Delete the app directory instead of packing it into archive/apps/",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Remove even if a site has it installed or another app depends on it",
)
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False, help="No confirmation")
def app_remove(name: str, no_archive: bool, force: bool, assume_yes: bool):
    """Remove an app from the bench (like `bench remove-app`).

    Uninstalls its Python package and packs apps/NAME into
    archive/apps/NAME-<date>.tar.zst (unpack: tar --zstd -xf FILE -C apps/).
    The sites must not have it installed - run `grunt app uninstall NAME` first.
    """

    if name == CORE_APP:
        raise click.ClickException("the base grunt app cannot be removed.")
    app_dir = _apps_dir() / name
    if not app_dir.is_dir():
        raise click.ClickException(f"app '{name}' is not in the bench ({app_dir}).")

    problems = [
        f"installed on site {site} - `grunt app uninstall {name} --site {site}`"
        for site in site_manager.get_sites()
        if name in site_manager.get_installed_apps(site)
    ]
    problems += [f"app '{user}' depends on it" for user in dependents(_apps_dir(), name)]
    if problems:
        details = "\n".join(f"  • {p}" for p in problems)
        if not force:
            raise click.ClickException(f"cannot remove '{name}':\n{details}")
        click.echo(click.style(f"Removing anyway (--force):\n{details}", fg="yellow"))

    target = None if no_archive else _archive_path(name)
    action = "delete" if target is None else f"pack into {target}"
    if not assume_yes and not click.confirm(f"Remove app '{name}' ({action})?"):
        raise SystemExit("Cancelled.")

    try:
        package = uninstall_app_package(app_dir)
    except subprocess.CalledProcessError as e:
        raise click.ClickException(f"package uninstall failed: {' '.join(map(str, e.cmd))}") from e
    if package:
        click.echo(f"  Python package {package} uninstalled")

    if target is not None:
        _archive_app(app_dir, target)
    shutil.rmtree(app_dir)
    click.echo(f"✓ App '{name}' removed" + ("" if target is None else f", archived to {target}"))


@app_group.command("list")
@click.option("--site", default=None, help="Site name")
def app_list(site: str | None):
    """Show installed apps."""

    _sites = site_manager.get_sites()
    target_site: str | None = site or (_sites[0] if _sites else None)
    if target_site is None:
        click.echo("Error: site not found.", err=True)
        raise SystemExit(1)

    site_file = site_manager.sites_dir / target_site / "grunt.site"
    site_config = json.loads(site_file.read_text())
    apps = site_config.get("installed_apps", [])
    click.echo(f"Site: {target_site}")
    for a in apps:
        click.echo(f"  • {a}")


@app_group.command("types")
@click.argument("names", nargs=-1)
@click.option("--check", is_flag=True, help="Write nothing; exit 1 when a file is out of date.")
def app_types(names: tuple[str, ...], check: bool):
    """Regenerate the `call` registry (methods.generated.d.ts and .json).

    Reads every @grunt.whitelist method of the app - path, verb, parameters,
    return annotation - so `call` sends each method with its verb and client
    code gets the names autocompleted, the arguments checked and the result
    typed. Without NAMES, all apps.
    """
    apps_dir = _apps_dir()
    targets = list(names) or sorted(
        d.name for d in apps_dir.iterdir() if d.is_dir() and is_app(d) and (d / d.name).is_dir()
    )
    stale = []
    for name in targets:
        app_dir = apps_dir / name
        if not (app_dir / name).is_dir():
            raise click.ClickException(f"App {name!r} not found in {apps_dir}")
        r = typegen.generate(app_dir, write=not check)
        if not r.methods and not r.changed:
            continue
        mark = ("✗ out of date" if check else "✓ updated") if r.changed else "· up to date"
        click.echo(f"  {mark:14} {name:20} {r.methods:4} methods  {r.path.relative_to(apps_dir)}")
        if r.changed:
            stale.append(name)
    if check and stale:
        click.echo(f"Run: grunt app types {' '.join(stale)}", err=True)
        raise SystemExit(1)


@app_group.command("doctor")
@click.argument("name", required=False)
def app_doctor(name: str | None):
    """Check apps for structural errors and fix them.

    Without NAME, checks all apps.
    """

    apps_dir = site_manager.bench_dir / "apps"
    target_apps = (
        [name]
        if name
        else [d.name for d in apps_dir.iterdir() if d.is_dir() and not d.name.startswith(".")]
    )

    for app_name in target_apps:
        app_path = apps_dir / app_name
        click.echo(f"🩺 Checking app: {click.style(app_name, fg='cyan')}")

        # 1. Перевірка Git
        git_dir = app_path / ".git"
        if not git_dir.is_dir():
            click.echo(f"  [!] Git is not initialized. {click.style('Fixing...', fg='yellow')}")
            try:
                subprocess.run(["git", "init"], cwd=str(app_path), check=True, capture_output=True)

                # Додаємо базовий .gitignore
                gitignore = app_path / ".gitignore"
                if not gitignore.exists():
                    content = "__pycache__/\n*.py[cod]\n.env\n.venv/\nnode_modules/\ndist/\n"
                    gitignore.write_text(content)

                click.echo(f"  {click.style('✓', fg='green')} Git repository created.")
            except Exception as e:
                click.echo(f"  {click.style('✗', fg='red')} Git initialization failed: {e}")

        # 2. Перевірка маніфесту ([tool.grunt] у pyproject.toml)
        pyproject = app_path / "pyproject.toml"
        if not pyproject.exists():
            click.echo(f"  {click.style('✗', fg='red')} pyproject.toml is missing.")
        elif not is_app(app_path):
            click.echo(f"  [!] [tool.grunt] is missing. {click.style('Adding...', fg='yellow')}")
            title = json.dumps(app_name.replace("_", " ").title(), ensure_ascii=False)
            text = pyproject.read_text().rstrip("\n")
            pyproject.write_text(f"{text}\n\n[tool.grunt]\ntitle = {title}\n")
            click.echo(f"  {click.style('✓', fg='green')} [tool.grunt] added.")

        # 3. Перевірка пакету (__init__.py)
        pkg_dir = app_path / app_name
        if pkg_dir.is_dir():
            init_py = pkg_dir / "__init__.py"
            if not init_py.exists():
                click.echo(
                    f"  [!] {app_name}/__init__.py is missing. "
                    f"{click.style('Creating...', fg='yellow')}"
                )
                init_py.touch()
                click.echo(f"  {click.style('✓', fg='green')} __init__.py created.")

    click.echo(f"\n{click.style('Doctor finished!', bold=True)}")


@app_group.command("export")
@click.argument("name")
def app_export(name: str) -> None:
    """Copy the app's DocType JSON files to apps/<name>/exported_doctypes/ (no server needed)."""
    app_dir = site_manager.bench_dir / "apps" / name
    if not app_dir.is_dir():
        click.echo(f"Error: app '{name}' not found ({app_dir}).", err=True)
        raise SystemExit(1)
    dt_files = sorted(app_dir.glob("*/doctypes/*/*.json"))
    if not dt_files:
        click.echo(f"No DocType JSON found in {app_dir}.")
        return
    out_dir = app_dir / "exported_doctypes"
    out_dir.mkdir(exist_ok=True)
    for dt_file in dt_files:
        shutil.copyfile(dt_file, out_dir / dt_file.name)
    click.echo(f"✓ Exported {len(dt_files)} DocType(s) to {out_dir}")
