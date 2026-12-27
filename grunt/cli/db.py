import asyncio
from contextlib import suppress

import click
from taskiq import InMemoryBroker
lazy from sqlalchemy import inspect

from grunt.local import system_context
lazy from grunt.apps.conflicts import DoctypeConflictError
lazy from grunt.apps.required import DependencyCycleError, MissingAppError
lazy from grunt.backups import (
    BackupBusyError,
    create_backup,
    get_backup,
    list_backups,
    restore_backup,
)
lazy from grunt.cli.progress import cli_progress
lazy from grunt.cli.utils import _site_session, resolve_site
lazy from grunt.db.dialects.archive import BackupError
lazy from grunt.db.write_intent import set_process_default
lazy from grunt.metadata.compiler import (
    SA_METADATA,
    compile_doctype_to_table,
    preview_sync,
    sync_table,
    table_index_names,
)
lazy from grunt.metadata.extensions import extensions_for_site
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.metadata.shared_tables import shared_column_conflicts
lazy from grunt.metadata.store import meta_table
lazy from grunt.search.service import search_index_service
lazy from grunt.site.manager import current_site, site_manager
lazy from grunt.startup.app_install import (
    record_migrated_versions,
    register_installed_app_doctypes,
    sync_installed_apps,
)
lazy from grunt.startup.doctypes import bundled_core_doctypes, load_core_doctypes
lazy from grunt.startup.fixtures import load_core_fixtures
lazy from grunt.startup.settings import seed_system_settings
lazy from grunt.startup.workspaces import seed_grunt_workspace
lazy from grunt.storage.cloud import Rclone, RemoteError, load_remote
lazy from grunt.storage.cloud.backups import (
    fetch_backup,
    list_remote_backups,
    upload_backup,
)
lazy from grunt.tasks.broker import broker
lazy from grunt.utils.sizes import human_size


@click.group("db")
def db_group():
    """Database management commands."""
    pass


def _missing_tables(connection) -> list[str]:
    """The infrastructure tables (``SA_METADATA``) the database doesn't have yet."""
    existing = set(inspect(connection).get_table_names())
    return sorted(name for name in SA_METADATA.tables if name not in existing)


async def _has_doctype_table(session) -> bool:
    """Whether the table that stores DocType definitions exists (not on a fresh site)."""
    conn = await session.connection()
    name = meta_table().name
    return await conn.run_sync(lambda c: inspect(c).has_table(name))


@click.command("migrate")
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show the planned DocType table changes; change nothing (no Alembic, app JSON, fixtures)",
)
@click.option("--site", default=None, help="Site name")
@click.option("--no-alembic", is_flag=True, help="Skip the Alembic schema-history migrations")
def db_migrate(dry_run: bool, site: str | None, no_alembic: bool) -> None:
    """Sync the database schema: Alembic migrations + system tables + DocType tables + fixtures.

    Run it after:
    - A framework update (new Alembic migrations, core DocTypes or field changes)
    - Adding new DocTypes in Studio
    - Installing new apps with DocTypes
    - Changes to fixture files (00_workspace.json etc.)
    """

    async def _run() -> list[str]:
        if dry_run:
            # Reads only: SQLite's plain BEGIN, not the write lock (BEGIN IMMEDIATE).
            set_process_default(False)

        broker_started = False
        failed: list[str] = []

        try:
            # A dry run enqueues nothing - and an in-memory broker's startup boots
            # the worker side, which brings the sites' schema up.
            if not dry_run:
                await broker.startup()
                broker_started = True

            sites = [site] if site else site_manager.get_sites()
            if not sites:
                click.echo("No sites found.", err=True)
                raise SystemExit(1)

            for site_name in sites:
                click.echo(f"\n── Site: {site_name} ──")
                token = current_site.set(site_name)
                try:
                    eng = site_manager.get_engine(site_name)
                    maker = site_manager.get_session_maker(site_name)

                    # 1. Shared infrastructure tables (MultiLink junction, outbox, etc.)
                    click.echo("  [1/4] Infrastructure tables (SA_METADATA)...")
                    if dry_run:
                        async with eng.connect() as conn:
                            missing = await conn.run_sync(_missing_tables)
                        for name in missing:
                            click.echo(f"    [dry-run] would create table {name}")
                    else:
                        async with eng.begin() as conn:
                            await conn.run_sync(SA_METADATA.create_all)
                        await search_index_service.ensure_table(eng)

                    # 2. Alembic history - schema/data patches for existing sites.
                    #    Fresh site -> stamp head; existing -> upgrade. Not
                    #    offline-previewable, so --dry-run skips it.
                    if no_alembic or dry_run:
                        why = "--no-alembic" if no_alembic else "dry-run"
                        click.echo(f"  [2/4] Alembic: skipped ({why}).")
                    else:
                        from grunt.db.alembic_utils import DatabaseAheadError, sync_site

                        db_url = site_manager.get_database_url(site_name)
                        try:
                            outcome = await asyncio.to_thread(sync_site, db_url)
                        except DatabaseAheadError as e:
                            failed.append(f"{site_name}: {e}")
                            click.echo(f"  [2/4] Alembic — [error] {e}", err=True)
                            continue
                        click.echo(f"  [2/4] Alembic — {outcome}.")
                        # A data migration may have rewritten rows the caches
                        # hold - every run, not only an upgrading one, so a drop
                        # that failed after a committed upgrade is retried.
                        from grunt.cache.site import drop_site_caches

                        await drop_site_caches(site_name)

                    # 3. DocType tables
                    click.echo("  [3/4] DocType tables (sync_table)...")
                    async with maker() as session:
                        # A fresh database has no DocType table to read definitions
                        # from - its plan is the bundled core JSON, every table new.
                        fresh = dry_run and not await _has_doctype_table(session)
                        if fresh:
                            click.echo("    [dry-run] fresh database: the core DocTypes as bundled")
                        else:
                            # A dry run merges the core JSON in memory only
                            # (sync_db=False): the plan below compares it with the
                            # tables, nothing is written.
                            await load_core_doctypes(
                                session,
                                sync_db=not dry_run,
                                extensions=extensions_for_site(site_name),
                            )
                        # Hydrate Studio-created DocTypes too - list_all()'s
                        # lazy branch only fires once _known_names is populated.
                        # (register_installed_app_doctypes below does it otherwise.)
                        if dry_run and not fresh:
                            await doctype_registry.load_all(session)

                        # App DocTypes changed in JSON: register/update syncs
                        # their tables from the new definition right here, so
                        # the loop below skips them instead of syncing the
                        # stale stored one first.
                        from_json: set[str] = set()
                        if dry_run:
                            click.echo(
                                "    [dry-run] installed apps' changed DocType JSON is not"
                                " previewed - only what the database already defines"
                            )
                        else:
                            try:
                                from_json = await register_installed_app_doctypes(
                                    session, site_name
                                )
                            except (
                                MissingAppError,
                                DependencyCycleError,
                                DoctypeConflictError,
                            ) as e:
                                failed.append(f"{site_name}: {e}")
                                click.echo(f"    [error] {e}", err=True)
                                continue
                            for name in sorted(from_json):
                                click.echo(f"    synced (from JSON): {name}")

                        all_dts = (
                            bundled_core_doctypes(extensions_for_site(site_name))
                            if fresh
                            else await doctype_registry.list_all()
                        )

                        checked = changed = len(from_json)
                        skipped = 0
                        # Indexes each table's DocTypes define - one DocType's sync must
                        # not drop what another on the same table (table_name) needs.
                        defined: dict[str, dict[str, set[str]]] = {}
                        for dt in all_dts:
                            if dt.has_table:
                                table = compile_doctype_to_table(dt)
                                defined.setdefault(table.name, {})[dt.name] = table_index_names(
                                    table
                                )

                        def keep_for(dt, defined=defined) -> set[str]:
                            others = defined.get(compile_doctype_to_table(dt).name, {})
                            return set().union(*(v for k, v in others.items() if k != dt.name))

                        # DocTypes that disagree on a shared column are left as
                        # they are: syncing each would alter it back and forth.
                        disputed: set[str] = set()
                        for conflict in shared_column_conflicts(all_dts):
                            disputed |= {conflict.doctype, conflict.other}
                            failed.append(f"{site_name}: {conflict}")
                            click.echo(f"    [error] shared table: {conflict}", err=True)

                        async with cli_progress("DocType tables", unit=None) as progress:
                            progress.set(total=len(all_dts))
                            for dt in all_dts:
                                progress.advance(1)
                                try:
                                    if dt.name in from_json or dt.name in disputed:
                                        continue
                                    if not dt.has_table:
                                        skipped += 1
                                        continue
                                    if dry_run:
                                        plan = await preview_sync(
                                            dt,
                                            session=session,
                                            drop_indexes=True,
                                            keep=keep_for(dt),
                                        )
                                        for line in plan:
                                            click.echo(f"    [dry-run] {dt.name}: {line}")
                                        changed += bool(plan)
                                    elif await sync_table(
                                        dt,
                                        eng,
                                        session=session,
                                        rebuild=True,
                                        drop_indexes=True,
                                        keep=keep_for(dt),
                                    ):
                                        click.echo(f"    synced: {dt.name}")
                                        changed += 1
                                    checked += 1
                                except Exception as e:
                                    failed.append(f"{site_name}: {dt.name}")
                                    click.echo(f"    [error] {dt.name}: {e}", err=True)

                        # Global search index: drop DocTypes switched out of it
                        # (in_global_search off, is_log, deleted) - incl. ones
                        # flipped in core/app JSON, which bypass registry.update.
                        if not dry_run:
                            purged = await search_index_service.purge_excluded(session, all_dts)
                            if purged:
                                click.echo(f"    search index: removed {purged} entries")
                            # Entries built under other settings (a field hidden
                            # since, a search field added) - rebuilt per DocType.
                            # Not of the skipped ones: their table may lack a column.
                            synced = [dt for dt in all_dts if dt.name not in disputed]
                            for name in await search_index_service.refresh_stale(session, synced):
                                click.echo(f"    search index: reindexed {name}")

                        if dry_run:
                            await session.rollback()
                        else:
                            await session.commit()

                    click.echo(
                        f"  Done: {checked} checked, {changed} changed,"
                        f" {skipped} skipped (virtual)."
                    )

                    # 4. Seed fixtures (skip on dry-run)
                    if dry_run:
                        click.echo("  [4/4] Seed fixtures: skipped (dry-run).")
                    else:
                        click.echo("  [4/4] Seed fixtures...")
                        async with maker() as session:
                            await seed_system_settings(session, eng)
                            await load_core_fixtures(session, eng)
                            await seed_grunt_workspace(session, eng)
                            await session.commit()

                        try:
                            async with maker() as session:
                                await sync_installed_apps(
                                    session, site_name, doctypes_registered=True
                                )
                                await session.commit()
                            click.echo("  Fixtures applied.")
                        except (
                            MissingAppError,
                            DependencyCycleError,
                            DoctypeConflictError,
                        ) as e:
                            failed.append(f"{site_name}: {e}")
                            click.echo(f"    [error] {e}", err=True)

                        # The versions this database is now migrated to.
                        if not any(f.startswith(f"{site_name}:") for f in failed):
                            async with maker() as session, system_context(session, eng):
                                changes = await record_migrated_versions()
                                await session.commit()
                            for app, was, now in changes:
                                click.echo(f"  {app}: {was or '-'} → {now or '-'}")

                    # 5. Trigger hot-reload for running servers - nothing to reload
                    #    after a dry run.
                    if not dry_run:
                        reload_file = site_manager.sites_dir / site_name / ".reload_meta"
                        reload_file.touch()
                        click.echo("  Hot-reload triggered.")
                finally:
                    current_site.reset(token)
        finally:
            if broker_started:
                if isinstance(broker, InMemoryBroker):
                    with suppress(Exception):
                        await broker.wait_all()
                with suppress(Exception):
                    await broker.shutdown()

            for eng in list(site_manager.engines.values()):
                with suppress(Exception):
                    await eng.dispose()

            site_manager.engines.clear()
            site_manager.session_makers.clear()

        return failed

    failed = asyncio.run(_run())
    if failed:
        click.echo(f"\nMigration finished with errors ({len(failed)}):", err=True)
        for item in failed:
            click.echo(f"  {item}", err=True)
        raise SystemExit(1)
    click.echo("\nDry run complete - nothing changed." if dry_run else "\nMigration complete.")


@db_group.command("trim-tables")
@click.option("--doctype", "-d", default=None, help="Specific DocType to process")
@click.option("--dry-run", is_flag=True, help="Only show what would be removed")
@click.option("--quiet", "-q", is_flag=True, help="Do not print information")
@click.option("--site", default=None, help="Site name")
def db_trim_tables(doctype: str | None, dry_run: bool, quiet: bool, site: str | None) -> None:
    """Drop table columns that are not in the metadata (DocType)."""

    async def _run() -> None:

        sites = [site] if site else site_manager.get_sites()
        if not sites:
            click.echo("No sites found.", err=True)
            raise SystemExit(1)

        for site_name in sites:
            if not quiet:
                click.echo(f"\n── Site: {site_name} ──")
            token = current_site.set(site_name)
            try:
                eng = site_manager.get_engine(site_name)
                maker = site_manager.get_session_maker(site_name)

                async with maker() as session:
                    # Hydrate every DocType (core + Studio) from the DB so we
                    # can iterate them - reads only, no schema/JSON merge here.
                    await doctype_registry.load_all(session)

                    async with system_context(session, eng):
                        from grunt.document.meta import Meta

                        all_metas = [
                            Meta(dt) for dt in await doctype_registry.list_all() if dt.has_table
                        ]
                        if doctype:
                            target_meta = await doctype_registry.get_meta(doctype)
                            if target_meta is None:
                                click.echo(f"DocType '{doctype}' not found.", err=True)
                                raise SystemExit(1)
                            metas = [target_meta]
                        else:
                            metas = all_metas

                # Several DocTypes may share a table (table_name) - a column is kept
                # while any of them still defines it.
                shared: dict[str, set[str]] = {}
                for m in all_metas:
                    shared.setdefault(m.table_name, set()).update(m.get_valid_columns())

                # Trim only after the session is closed: its transaction (BEGIN
                # IMMEDIATE) would lock out trim_table's own connection.
                for m in metas:
                    await m.trim_table(
                        engine=eng,
                        dry_run=dry_run,
                        quiet=quiet,
                        keep=shared.get(m.table_name, ()),
                    )
            finally:
                current_site.reset(token)

        if not quiet:
            click.echo("\nColumn cleanup complete.")

    asyncio.run(_run())


def _resolve_site(site: str | None) -> str:

    return site or site_manager.get_active_site()


@db_group.command("backup")
@click.option("--site", default=None, help="Site name")
@click.option("--no-database", is_flag=True, help="Without the database")
@click.option("--no-files", is_flag=True, help="Without uploaded files")
@click.option("--no-config", is_flag=True, help="Without the site .env")
@click.option(
    "--wait",
    type=click.IntRange(min=0),
    default=0,
    show_default=True,
    help="Seconds to wait for another backup of the site (e.g. the scheduled one) to finish",
)
def db_backup(site: str | None, no_database: bool, no_files: bool, no_config: bool, wait: int):
    """Back up the site to sites/<site>/backups/ (database, files, .env)."""

    async def run(wait: int):
        async with cli_progress("Backup") as progress:
            return await create_backup(
                _resolve_site(site),
                with_database=not no_database,
                with_files=not no_files,
                with_config=not no_config,
                progress=progress,
                wait=wait,
            )

    try:
        try:
            backup = asyncio.run(run(0))
        except BackupBusyError:
            if not wait:
                raise
            click.echo(
                f"Another backup is being made right now - waiting up to {wait} s for it to finish",
                err=True,
            )
            backup = asyncio.run(run(wait))
    except BackupError as e:
        raise click.ClickException(str(e)) from e
    for kind, path in sorted(backup.files.items()):
        click.echo(f"{kind:9} {path}")


@db_group.command("backups")
@click.option("--site", default=None, help="Site name")
def db_backups(site: str | None):
    """Show the site's backups (newest first)."""

    for backup in list_backups(_resolve_site(site)):
        kinds = ", ".join(sorted(backup.files))
        click.echo(f"{backup.id}  {human_size(backup.size()):>10}  {kinds}")


@db_group.command("restore")
@click.argument("backup_id")
@click.option("--site", default=None, help="Site name")
@click.option("--with-files", is_flag=True, help="Restore uploaded files too")
@click.option("--yes", is_flag=True, help="Do not ask for confirmation")
def db_restore(backup_id: str, site: str | None, with_files: bool, yes: bool):
    """Restore the site from a backup (ID from `grunt db backups`).

    Stop the server and worker before restoring. The current database (and files with
    --with-files) are moved to backups/pre-restore-<time>/, so the restore
    can be rolled back.
    """

    target = _resolve_site(site)
    backup = get_backup(target, backup_id)
    if backup is None:
        raise click.ClickException(f"Backup {backup_id} does not exist; see `grunt db backups`")
    if not yes:
        click.confirm(
            f"Replace the database{' and files' if with_files else ''} of site {target} "
            f"with backup {backup_id}? The server and worker must be stopped.",
            abort=True,
        )

    async def run():
        async with cli_progress("Restore") as progress:
            return await asyncio.to_thread(
                restore_backup, target, backup, with_files=with_files, progress=progress
            )

    try:
        aside = asyncio.run(run())
    except BackupError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"Restored from {backup_id}. Previous state: {aside}")


def _cloud_remote(site: str, name: str):
    """Run *fn(remote, session)* inside the site's context - see the cloud commands."""

    async def run(fn):

        async with _site_session(site) as (session, eng), system_context(session, eng):
            remote = await load_remote(name)
            await session.commit()
            result = await fn(remote)
            await session.commit()
            return result

    return run


@db_group.command("cloud-backups")
@click.argument("remote")
@click.option("--site", default=None, help="Site name")
def db_cloud_backups(remote: str, site: str | None):
    """Show the backups kept in the cloud storage REMOTE (a StorageRemote name)."""

    target = _resolve_site(site)

    async def listing(row):
        async with Rclone(row) as rc:
            return await list_remote_backups(rc, target)

    try:
        rows = asyncio.run(_cloud_remote(target, remote)(listing))
    except RemoteError as e:
        raise click.ClickException(str(e)) from e
    for row in rows:
        mark = "  (on the server)" if row["on_server"] else ""
        click.echo(f"{row['id']}  {human_size(row['size']):>10}  {', '.join(row['kinds'])}{mark}")


@db_group.command("fetch-backup")
@click.argument("remote")
@click.argument("backup_id")
@click.option("--site", default=None, help="Site name")
def db_fetch_backup(remote: str, backup_id: str, site: str | None):
    """Download the backup BACKUP_ID from the cloud storage REMOTE into backups/.

    Then restore it with `grunt db restore BACKUP_ID`. Without a working
    database (no StorageRemote to read), use plain rclone with the config
    saved from the storage's «Show rclone config».
    """

    target = _resolve_site(site)

    async def fetch(row):
        async with cli_progress("Download") as progress:
            progress.set(stage=f"Downloading {backup_id} from {remote}")
            return await fetch_backup(target, row, backup_id, progress)

    try:
        backup = asyncio.run(_cloud_remote(target, remote)(fetch))
    except RemoteError as e:
        raise click.ClickException(str(e)) from e
    for kind, path in sorted(backup.files.items()):
        click.echo(f"{kind:9} {path}")


@db_group.command("upload-backup")
@click.argument("remote")
@click.argument("backup_id", required=False)
@click.option("--site", default=None, help="Site name")
def db_upload_backup(remote: str, backup_id: str | None, site: str | None):
    """Upload a backup (the newest by default) to the cloud storage REMOTE."""

    target = _resolve_site(site)
    backup = get_backup(target, backup_id) if backup_id else next(iter(list_backups(target)), None)
    if backup is None:
        raise click.ClickException("No such backup; see `grunt db backups`")

    async def upload(row):
        async with cli_progress("Upload") as progress:
            progress.set(stage=f"Uploading {backup.id} to {remote}", total=backup.size())
            return await upload_backup(target, backup, row, progress)

    try:
        asyncio.run(_cloud_remote(target, remote)(upload))
    except RemoteError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"Uploaded {backup.id} to {remote}")


@db_group.command("rollback")
@click.argument("steps", default=1, type=click.IntRange(min=1))
@click.option("--site", default=None, help="Site name (default: the active site)")
def db_rollback(steps: int, site: str | None) -> None:
    """Roll back the last STEPS Alembic migrations of a site."""
    # alembic_utils first: it quiets alembic's plugin-setup chatter before alembic loads
    from grunt.db.alembic_utils import make_config  # isort: skip
    from alembic import command

    site_name = resolve_site(site)
    click.echo(f"Site: {site_name}")
    command.downgrade(make_config(site_manager.get_database_url(site_name)), f"-{steps}")


@db_group.command("history")
def db_history() -> None:
    """Show the Alembic migration history (shared by all sites)."""
    # alembic_utils first: it quiets alembic's plugin-setup chatter before alembic loads
    from grunt.db.alembic_utils import make_config  # isort: skip
    from alembic import command

    command.history(make_config(), verbose=True)
