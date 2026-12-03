import asyncio

import click

from grunt.cli.progress import cli_progress
from grunt.cli.utils import _site_session
from grunt.local import system_context
lazy from grunt.storage.doctypes.File.file import generate_missing_thumbnails
lazy from grunt.storage.gc import collect_garbage, verify
lazy from grunt.storage.images import compress_existing
lazy from grunt.storage.spaces import assign_spaces


@click.group("files")
def files_group():
    """Files: storage maintenance."""
    pass


@files_group.command("thumbnails")
@click.option("--site", default=None, help="Site name")
@click.option("--limit", default=500, show_default=True, help="Maximum thumbnails per run")
def files_thumbnails(site: str | None, limit: int):
    """Create thumbnails (images, PDF) for files uploaded without them."""

    async def _run():

        async with (
            _site_session(site) as (session, eng),
            system_context(session, eng),
            cli_progress("Thumbnails", unit=None) as progress,
        ):
            made = await generate_missing_thumbnails(limit, progress)
            await session.commit()
        click.echo(f"Thumbnails created: {made}")

    asyncio.run(_run())


@files_group.command("gc")
@click.option("--site", default=None, help="Site name")
@click.option(
    "--grace", default=3600, show_default=True, help="Keep unreferenced blobs younger than this (s)"
)
def files_gc(site: str | None, grace: int):
    """Delete stored files no File record (nor the trash) refers to."""

    async def _run():

        async with (
            _site_session(site) as (session, eng),
            system_context(session, eng),
            cli_progress("Garbage collection", unit=None) as progress,
        ):
            report = await collect_garbage(grace, progress)
        click.echo(
            f"Freed {report['freed_blobs']} file(s), {report['freed_bytes'] / 1048576:.1f} MB; "
            f"abandoned uploads removed: {report['tmp_removed']}"
        )

    asyncio.run(_run())


@files_group.command("verify")
@click.option("--site", default=None, help="Site name")
@click.option("--rehash", is_flag=True, help="Also re-hash every stored file (slow)")
def files_verify(site: str | None, rehash: bool):
    """Check File records against the stored files."""

    async def _run():

        async with (
            _site_session(site) as (session, eng),
            system_context(session, eng),
            cli_progress("Verify") as progress,
        ):
            report = await verify(rehash, progress)
        labels = {
            "missing": "File records without a stored file",
            "unreferenced": "Stored files without a File record (freed by `grunt files gc`)",
            "corrupt": "Stored files whose content no longer matches their hash",
        }
        for kind, label in labels.items():
            items = report[kind]
            click.echo(f"{label}: {len(items)}")
            for item in items[:20]:
                click.echo(f"  {item}")
        if report["missing"] or report["corrupt"]:
            raise SystemExit(1)

    asyncio.run(_run())


@files_group.command("compress")
@click.option("--site", default=None, help="Site name")
@click.option("--apply", is_flag=True, help="Replace the files (default: only measure)")
@click.option("--limit", default=None, type=int, help="Maximum stored images per run")
def files_compress(site: str | None, apply: bool, limit: int | None):
    """Compress images uploaded before compression was on (System Settings → Files)."""

    async def _run():

        async with (
            _site_session(site) as (session, eng),
            system_context(session, eng),
            cli_progress("Compress", unit=None) as progress,
        ):
            report = await compress_existing(apply=apply, limit=limit, progress=progress)
        mb = 1024 * 1024
        saved = report["before"] - report["after"]
        click.echo(
            f"Images: {report['blobs']} ({report['files']} File record(s)), "
            f"{report['before'] / mb:.1f} MB -> {report['after'] / mb:.1f} MB, "
            f"{'saved' if apply else 'would save'} {saved / mb:.1f} MB"
            + ("; the old copies go with `grunt files gc`" if apply else " - dry run, pass --apply")
        )

    asyncio.run(_run())


@files_group.command("assign-spaces")
@click.option("--site", default=None, help="Site name")
@click.option("--apply", is_flag=True, help="Carry out the move (default: only show it)")
@click.option("--fallback-owner", default=None, help="Owner for items whose author is gone")
def files_assign_spaces(site: str | None, apply: bool, fallback_owner: str | None):
    """Move library folders and unfiled files into their authors' personal spaces."""

    async def _run():

        async with _site_session(site) as (session, eng), system_context(session, eng):
            report = await assign_spaces(apply=apply, fallback_owner=fallback_owner)
        for item in report["folders"]:
            click.echo(f"folder  {item['folder']}  ->  {item['owner']}")
        for item in report["files"]:
            click.echo(f"file    {item['file']}  ->  {item['owner']}")
        for item in report["skipped"]:
            click.echo(f"skipped {item} - no such user (use --fallback-owner)")
        click.echo(
            f"Folders: {len(report['folders'])}, files: {len(report['files'])}, "
            f"skipped: {len(report['skipped'])}"
            + ("" if apply else " - dry run, pass --apply to move")
        )

    asyncio.run(_run())
