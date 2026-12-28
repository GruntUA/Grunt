"""Startup - sync installed apps: DocTypes, fixtures, standard records, workspace.

Runs on every ``grunt migrate`` / ``grunt app install`` / ``grunt site create``:
re-reads each installed app's metadata from disk and applies it to the DB.
"""

import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from grunt.db.api import db
from grunt.local import require_session, system_context
from grunt.log import log
lazy from grunt.apps.conflicts import (
    doctype_conflicts,
    ensure_no_conflicts,
    ensure_shared_columns_agree,
    registry_conflicts,
    takes_over,
)
lazy from grunt.apps.loader import _iter_hooks_modules as iter_hooks_modules
lazy from grunt.apps.loader import register_record_hooks
lazy from grunt.apps.manifest import is_app, module_names, read_manifest
lazy from grunt.apps.required import ensure_site_dependencies
lazy from grunt.document.api import documents
lazy from grunt.document.registry import document_registry
lazy from grunt.fixtures import apply_doctype_fixture, read_fixture_dir
lazy from grunt.integrations import field_sources
lazy from grunt.metadata import store
lazy from grunt.metadata.doctype import DocType
lazy from grunt.metadata.extensions import DoctypeExtension, apply_extensions, site_extensions
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.metadata.shared_tables import table_of
lazy from grunt.metadata.source_sync import take_source
lazy from grunt.site.doctypes.AppMenu.app_menu import default_color
lazy from grunt.site.manager import site_manager
lazy from grunt.standard_records import apply_records
lazy from grunt.startup.workspaces import (
    _apply_workspace_fixture,
    _auto_seed_workspace,
    drop_app_menus,
)
lazy from grunt.utils.icons import ICON_URL, icon_svg, icon_url
lazy from grunt.version import app_version, framework_version


def _ensure_on_syspath(path: Path) -> None:
    entry = str(path)
    if entry not in sys.path:
        sys.path.insert(0, entry)


def _installed_version(app_name: str) -> str:
    """Version of the code of ``app_name`` that is on disk now (from git)."""

    if app_name == "grunt":
        return framework_version()
    return app_version(site_manager.bench_dir / "apps" / app_name)


async def record_migrated_versions() -> list[tuple[str, str | None, str | None]]:
    """Store in each GruntInstalledApp row the code version the site's database
    was just migrated with - "Стан системи" compares it with the running code.
    Runs inside a grunt context. Returns the changes: ``(app, was, now)``."""

    changes: list[tuple[str, str | None, str | None]] = []
    for row in await documents.get_list("GruntInstalledApp", fields=["name", "version"]):
        version = _installed_version(row["name"])
        if row.get("version") != version:
            await documents.set_value("GruntInstalledApp", row["name"], "version", version)
            changes.append((row["name"], row.get("version"), version))
    return changes


def _app_image(app_name: str, manifest: dict[str, Any], menu: dict[str, Any]) -> str:
    """The app's ``public/icon.svg`` when it ships one, else its menu's icon
    (the manifest's for an app without a menu) in the menu's color."""
    if (site_manager.bench_dir / "apps" / app_name / "public" / "icon.svg").is_file():
        return f"/assets/{app_name}/icon.svg"
    name = next((n for n in (menu.get("icon"), manifest["icon"]) if n and icon_svg(n)), "package")
    return icon_url(name, menu.get("color") or default_color(app_name))


async def sync_app_info() -> list[str]:
    """Refresh each installed app's image (:func:`_app_image`) and description
    (the manifest's, else the menu's). An image someone uploaded stays. Runs
    inside a grunt context. Returns the names of the changed rows."""

    menus: dict[str, dict[str, Any]] = {}
    for menu in await db.get_all(
        "AppMenu",
        fields=["app", "icon", "color", "description"],
        order_by="sequence asc",
        limit=None,
    ):
        menus.setdefault(menu.get("app") or "", menu)

    changed: list[str] = []
    for row in await db.get_all(
        "GruntInstalledApp", fields=["name", "image", "description"], limit=None
    ):
        name = row["name"]
        menu = menus.get(name, {})
        manifest = read_manifest(site_manager.bench_dir / "apps" / name)
        info = {"description": manifest["description"] or menu.get("description") or ""}
        if (row.get("image") or ICON_URL).startswith((ICON_URL, f"/assets/{name}/icon.svg")):
            info["image"] = _app_image(name, manifest, menu)
        update = {k: v for k, v in info.items() if (row.get(k) or "") != v}
        if update:
            await documents.save_doc("GruntInstalledApp", name, update)
            changed.append(name)
    return changed


async def _register_app_if_new(app_name: str, app_meta: dict) -> bool:
    """Create the GruntInstalledApp row if this is the app's first install.

    Returns True if this was the first install (the row didn't exist yet).
    """

    is_first_install = await documents.exists("GruntInstalledApp", {"name": app_name}) is None
    if is_first_install:
        await documents.new_doc(
            "GruntInstalledApp",
            {
                "name": app_name,
                "title": app_meta.get("title", app_name),
                "version": _installed_version(app_name),
                "modules": app_meta.get("modules", []),
            },
        )
        log.info("startup.app_registered", app=app_name)
    return is_first_install


async def _register_app_doctypes(
    session: AsyncSession,
    eng: Any,
    app_dir: Any,
    app_name: str,
    app_modules: set[str],
    extensions: dict[str, list[DoctypeExtension]] | None = None,
) -> set[str]:
    """Auto-register/update DocTypes found in the app's ``<module>/doctypes/`` dirs.

    Each one is its JSON plus the fields other installed apps add to it
    (*extensions*, see :mod:`grunt.metadata.extensions`) - merged before the
    comparison with the stored definition, so they neither vanish nor flap.

    Returns the names whose table was synced by the register/update call.
    """

    manifest = read_manifest(app_dir)
    adopts = set(manifest["adopts"])
    dependencies = {d if isinstance(d, str) else d.get("name") for d in manifest["depends_on"]}
    synced: set[str] = set()
    for module in app_modules:
        doctypes_dir = app_dir / module / "doctypes"
        if not doctypes_dir.exists():
            continue
        for dt_dir in sorted(doctypes_dir.iterdir()):
            if not dt_dir.is_dir() or dt_dir.name.startswith((".", "_")):
                continue
            dt_file = dt_dir / f"{dt_dir.name}.json"
            if not dt_file.exists():
                continue
            try:
                dt_data = json.loads(dt_file.read_text())
                dt_name = dt_data.get("name", "")
                if not dt_name:
                    continue
                dt_obj = DocType.model_validate(dt_data)
                # The app whose directory holds the JSON owns the DocType - an
                # "app" copied along with an adopted DocType's JSON included.
                dt_obj.app = app_name
                dt_obj.permissions_base = list(dt_obj.permissions)
                dt_obj = apply_extensions(dt_obj, (extensions or {}).get(dt_name))
                if dt_name not in doctype_registry._doctypes:
                    async with session.begin_nested():
                        await doctype_registry.register(dt_obj, session, eng, sync=True)
                        await store.set_base(
                            session, dt_name, store.Base(dt_obj.model_dump(mode="json"), [])
                        )
                    synced.add(dt_name)
                    log.info("startup.app_doctype_registered", app=app_name, doctype=dt_name)
                else:
                    existing_dt = doctype_registry._doctypes[dt_name]
                    adopted = (
                        existing_dt.app != app_name
                        and dt_name in adopts
                        and existing_dt.app in dependencies
                    )
                    if adopted and table_of(existing_dt) != table_of(dt_obj):
                        # The rows would be left behind in the old table.
                        log.error(
                            "startup.app_doctype_adopt_table_changed",
                            app=app_name,
                            doctype=dt_name,
                            table=table_of(existing_dt),
                            hint=f'set "table_name": "{table_of(existing_dt)}" in its JSON',
                        )
                        continue
                    if adopted:
                        # A DocType moving to this app from one it depends on
                        # (``adopts``) - its table and rows stay.
                        log.info(
                            "startup.app_doctype_adopted",
                            app=app_name,
                            doctype=dt_name,
                            from_app=existing_dt.app,
                        )
                    elif existing_dt.app and existing_dt.app != app_name:
                        if takes_over(app_dir.parent, existing_dt.app, dt_name, app_name):
                            # The new owner took it over - this app's copy is stale.
                            continue
                        # Name collision with a doctype owned by a different
                        # app (or grunt core) - updating here would silently
                        # overwrite it, and whichever app's sync runs last
                        # would "win" on every migrate. _check_conflicts
                        # refuses it up front; this keeps the stored one.
                        log.error(
                            "startup.app_doctype_name_collision",
                            app=app_name,
                            doctype=dt_name,
                            owned_by=existing_dt.app,
                        )
                        continue
                    elif not existing_dt.app and existing_dt.module not in module_names(
                        app_modules
                    ):
                        # A DocType created on the site, not exported to this app.
                        log.error(
                            "startup.app_doctype_name_collision",
                            app=app_name,
                            doctype=dt_name,
                            owned_by="site",
                        )
                        continue
                    # What the site changed survives the app's JSON.
                    was = await store.get_base(session, dt_name)
                    merged, base = take_source(
                        existing_dt, was, dt_obj, check=doctype_registry.validate
                    )
                    changed = existing_dt.model_dump(mode="json") != merged.model_dump(mode="json")
                    if changed or base != was:
                        async with session.begin_nested():
                            if changed:
                                await doctype_registry.update(merged, session, eng, sync=True)
                            await store.set_base(session, dt_name, base)
                    if changed:
                        synced.add(dt_name)
                        log.info("startup.app_doctype_updated", app=app_name, doctype=dt_name)
            except Exception as e:
                log.warning(
                    "startup.app_doctype_register_failed",
                    app=app_name,
                    file=dt_file.name,
                    error=str(e),
                )
    return synced


def _check_conflicts(
    installed_apps: list[str], extensions: dict[str, list[DoctypeExtension]]
) -> None:
    """Refuse (DoctypeConflictError) before any app DocType is written when a
    name is defined twice - on disk or against what the site stores - or the
    files disagree on a column of a shared table."""
    apps_dir = site_manager.bench_dir / "apps"
    ensure_no_conflicts(doctype_conflicts(apps_dir, installed_apps))
    ensure_no_conflicts(registry_conflicts(apps_dir, installed_apps))
    ensure_shared_columns_agree(apps_dir, installed_apps, extensions)
    field_sources.ensure_no_owner_conflicts(_declared_field_sources(apps_dir, installed_apps))


def _declared_field_sources(apps_dir: Path, apps: list[str]) -> dict[str, dict[str, dict]]:
    """``field_sources`` of the apps' ``hooks.py`` on disk, merged per app."""
    found: dict[str, dict[str, dict]] = {}
    for app in apps:
        app_dir = apps_dir / app
        if not app_dir.is_dir():
            continue
        merged: dict[str, dict] = {}
        for mod in iter_hooks_modules(app_dir):
            declared = getattr(mod, "field_sources", None) or {}
            for doctype, fields in field_sources.normalized_sources(declared).items():
                merged.setdefault(doctype, {}).update(fields)
        if merged:
            found[app] = merged
    return found


async def register_installed_app_doctypes(session: AsyncSession, site_name: str) -> set[str]:
    """Register/update the DocTypes of every installed app from their JSON files.

    ``grunt migrate`` calls this before its table sync loop, so a changed app
    DocType is synced once, from its JSON - not first from the stale stored
    definition and then again by :func:`sync_installed_apps`. Returns the names
    already synced here, for the loop to skip.
    """

    site_file = site_manager.sites_dir / site_name / "grunt.site"
    if not site_file.exists():
        return set()

    for app_name in ensure_site_dependencies(site_file, site_manager.bench_dir / "apps"):
        log.info("startup.app_dependency_added", site=site_name, app=app_name)
    installed_apps = json.loads(site_file.read_text()).get("installed_apps", [])
    eng = site_manager.get_engine(site_name)
    extensions = site_extensions(site_manager.bench_dir / "apps", installed_apps)

    synced: set[str] = set()
    async with system_context(session, eng):
        await doctype_registry.load_all(session)
        _check_conflicts(installed_apps, extensions)
        for app_name in installed_apps:
            app_dir = site_manager.bench_dir / "apps" / app_name
            if app_name == "grunt" or not is_app(app_dir):
                continue
            app_modules = set(read_manifest(app_dir).get("modules", []))
            synced |= await _register_app_doctypes(
                session, eng, app_dir, app_name, app_modules, extensions
            )
    return synced


async def _apply_app_fixtures(
    session: AsyncSession,
    eng: Any,
    app_dir: Any,
    app_name: str,
    app_modules: set[str],
    app_meta: dict,
) -> bool:
    """Apply the app's fixture files and standard records. Returns True if an
    AppMenu fixture ran.

    AppMenu fixtures are deferred to the end: they may reference records
    created by other fixtures or standard records (e.g. home_page -> Page).
    """

    workspace_from_fixture = False
    deferred_menus: list[tuple[str, list]] = []
    for module in app_modules:
        fixtures_dir = app_dir / module / "fixtures"
        if not fixtures_dir.exists():
            continue
        for batch in read_fixture_dir(fixtures_dir):
            if batch.doctype == "AppMenu":
                deferred_menus.append((batch.label, batch.records))
                continue
            try:
                written = await apply_doctype_fixture(
                    batch.doctype, batch.records, session, eng, sync=batch.sync
                )
                if written:
                    log.info(
                        "startup.fixture_applied", app=app_name, file=batch.label, count=written
                    )
            except Exception as e:
                log.warning("startup.fixture_failed", app=app_name, file=batch.label, error=str(e))

    count = await apply_records(app_name, session, eng)
    if count:
        log.info("startup.standard_records_applied", app=app_name, count=count)

    for label, records in deferred_menus:
        try:
            workspace_from_fixture = await _apply_workspace_fixture(records, app_name, app_meta)
        except Exception as e:
            log.warning("startup.fixture_failed", app=app_name, file=label, error=str(e))

    return workspace_from_fixture


async def _seed_app_singletons(app_name: str) -> None:
    """Create the missing row of each of the app's singletons, from field defaults.

    A singleton is read as its one row - none means a 404 from ``get_doc`` and
    every reader inventing its own fallbacks. Created after the fixtures, so a
    fixture that ships the row wins; an existing row is never touched (a field
    added later gets its default via the column backfill in the compiler).
    """

    for dt in await doctype_registry.list_all():
        if dt.app != app_name or not dt.is_singleton or not dt.has_table:
            continue
        if await db.count(dt.name) > 0:
            continue
        try:
            async with require_session().begin_nested():
                await documents.new_doc(dt.name, {"name": dt.name})
            log.info("startup.app_singleton_seeded", app=app_name, doctype=dt.name)
        except Exception as e:
            log.warning(
                "startup.app_singleton_seed_failed", app=app_name, doctype=dt.name, error=str(e)
            )


async def _seed_app_workspace_from_registry(
    app_name: str, app_meta: dict, app_modules: set[str]
) -> None:
    """Auto-seed the workspace from registered DocTypes when no fixture provided one."""

    all_doctypes = await doctype_registry.list_all()
    names = module_names(app_modules)
    app_doctypes = [
        dt for dt in all_doctypes if dt.app == app_name and dt.module in names and not dt.is_child
    ]
    await _auto_seed_workspace(app_name, app_meta, app_doctypes)


async def _run_after_install_hook(
    session: AsyncSession, site_name: str, app_dir: Any, app_name: str
) -> None:
    """Call apps/<name>/install.py:after_install(session, site), if defined."""
    try:
        from grunt.utils.app_helpers import load_app_hook_module

        install_mod = load_app_hook_module(app_dir, app_name)
        if install_mod is not None and hasattr(install_mod, "after_install"):
            await install_mod.after_install(session, site_name)
            log.info("startup.after_install_ok", app=app_name)
    except Exception as e:
        log.warning("startup.after_install_failed", app=app_name, error=str(e))


async def sync_installed_apps(
    session: AsyncSession, site_name: str, *, doctypes_registered: bool = False
) -> None:
    """Sync DocTypes, fixtures, standard records and the workspace for every installed app.

    Reads ``grunt.site`` -> ``installed_apps`` (first adding the apps they
    ``depends_on``, see :mod:`grunt.apps.required`), loads each app's metadata
    (pyproject.toml), auto-registers DocTypes from the app's
    ``doctypes/`` directories if not yet in the registry, applies fixtures and
    standard records, then creates/updates a workspace with the app's DocTypes
    as sidebar items.

    ``doctypes_registered``: :func:`register_installed_app_doctypes` already
    ran in this process (``grunt migrate``) - skip reloading the registry and
    re-reading every app's DocType JSON.
    """

    site_file = site_manager.sites_dir / site_name / "grunt.site"
    if not site_file.exists():
        return

    for app_name in ensure_site_dependencies(site_file, site_manager.bench_dir / "apps"):
        log.info("startup.app_dependency_added", site=site_name, app=app_name)

    site_config = json.loads(site_file.read_text())
    installed_apps = site_config.get("installed_apps", [])
    eng = site_manager.get_engine(site_name)
    extensions = site_extensions(site_manager.bench_dir / "apps", installed_apps)

    _ensure_on_syspath(site_manager.bench_dir / "apps")

    async with system_context(session, eng):
        if not doctypes_registered:
            await doctype_registry.load_all(session)
            _check_conflicts(installed_apps, extensions)

        for app_name in installed_apps:
            if app_name == "grunt":
                continue  # already handled by seed_grunt_workspace

            app_dir = site_manager.bench_dir / "apps" / app_name
            if not is_app(app_dir):
                log.warning("startup.app_meta_not_found", app=app_name)
                continue
            app_meta = read_manifest(app_dir)

            # Controllers must be importable (sys.path) and their
            # doctype->module mapping indexed *before* fixtures run below -
            # otherwise document_registry.get() silently falls back to the
            # generic Document base and custom validate()/on_update() hooks
            # never fire for fixture-seeded records.
            _ensure_on_syspath(app_dir)
            document_registry.index_external_app_controllers(app_dir)
            # Its code events / channels / permissions - its standard records name them.
            register_record_hooks(app_dir)

            is_first_install = await _register_app_if_new(app_name, app_meta)
            app_modules = set(app_meta.get("modules", []))

            if not doctypes_registered:
                await _register_app_doctypes(
                    session, eng, app_dir, app_name, app_modules, extensions
                )
            workspace_from_fixture = await _apply_app_fixtures(
                session, eng, app_dir, app_name, app_modules, app_meta
            )
            await _seed_app_singletons(app_name)

            # An app that only extends others (workspace = false) gets no menu of its own -
            # and loses the one an earlier sync made, before it switched to extends.
            if not workspace_from_fixture and app_meta.get("workspace", True):
                await _seed_app_workspace_from_registry(app_name, app_meta, app_modules)
            elif not workspace_from_fixture:
                await drop_app_menus(app_name)

            if is_first_install:
                await _run_after_install_hook(session, site_name, app_dir, app_name)

        await sync_app_info()
