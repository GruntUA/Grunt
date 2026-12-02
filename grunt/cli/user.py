import asyncio

import click

from grunt.auth.current import user_context
from grunt.cli.utils import _site_session
from grunt.db.api import GruntDB
lazy from grunt.auth.passwords import hash_password
lazy from grunt.auth.user_id_migration import migrate_user_ids, summary
lazy from grunt.auth.user_refs import count_user_refs, user_references
lazy from grunt.auth.users import create_user, get_user_by_email, list_users
lazy from grunt.cache.site import drop_site_caches
lazy from grunt.cli.utils import resolve_site

_db = GruntDB()  # stateless: reads through the context's session


@click.group("users")
def users_group():
    """Manage users."""
    pass


@users_group.command("create")
@click.option("--email", prompt="Email")
@click.option("--password", prompt="Password", hide_input=True, confirmation_prompt=True)
@click.option("--full-name", prompt="Full name")
@click.option("--site", default=None, help="Site name")
def users_create(email, password, full_name, site):
    """Create a new user."""

    async def _run():

        name_parts = full_name.strip().split()
        first_name = name_parts[0] if name_parts else full_name.strip()
        if len(name_parts) == 1:
            # User DocType requires last_name; fallback to first_name for single-token names.
            last_name = first_name
            middle_name = None
        elif len(name_parts) == 2:
            last_name = name_parts[1]
            middle_name = None
        else:
            last_name = name_parts[-1]
            middle_name = " ".join(name_parts[1:-1])

        async with _site_session(site) as (session, _eng):
            async with user_context(session, _eng):
                if await get_user_by_email(email) is not None:
                    click.echo(f"Error: user '{email}' already exists.", err=True)
                    raise SystemExit(1)
                user = await create_user(email, password, first_name, last_name, middle_name)
            await session.commit()

        label = "administrator" if "System Manager" in (user.roles or []) else "user"
        click.echo(f"Created {label}: {user.email} ({user.full_name})")

    asyncio.run(_run())


@users_group.command("list")
@click.option("--site", default=None, help="Site name")
def users_list(site):
    """List all users."""

    async def _run():

        async with (
            _site_session(site) as (session, _eng),
            user_context(session, _eng),
        ):
            users = await list_users()

        if not users:
            click.echo("No users.")
            return

        click.echo(f"{'Email':<35} {'Name':<25} Roles")
        click.echo("-" * 90)
        for u in users:
            roles = ", ".join(u.role_names) or "—"
            click.echo(f"{u.email:<35} {u.full_name:<25} {roles}")

    asyncio.run(_run())


@users_group.command("set-password")
@click.argument("email")
@click.option("--password", prompt="New password", hide_input=True, confirmation_prompt=True)
@click.option("--site", default=None, help="Site name")
def users_set_password(email, password, site):
    """Change a user's password."""

    async def _run():

        async with (
            _site_session(site) as (session, eng),
            user_context(session, eng),
        ):
            user = await get_user_by_email(email)
            if user is None:
                click.echo(f"Error: user '{email}' not found.", err=True)
                raise SystemExit(1)

            assert user.id
            await _db.set_value("User", user.id, {"hashed_password": await hash_password(password)})
            await session.commit()

        click.echo(f"Password changed for {email}.")

    asyncio.run(_run())


@users_group.command("refs")
@click.option("--site", default=None, help="Site name")
def users_refs(site):
    """List every column that holds a user, with row counts and values that
    name no user (read-only; checks the move to a stable user id, #357)."""

    async def _run():

        async with (
            _site_session(site) as (session, eng),
            user_context(session, eng),
        ):
            counts = await count_user_refs(session, await user_references())

        click.echo(f"{'DocType':<28} {'Field':<22} {'Kind':<10} {'Rows':>9} Unknown")
        click.echo("-" * 90)
        for c in counts:
            unknown = ""
            if c.unknown_count:
                more = c.unknown_count - len(c.unknown)
                unknown = f"{c.unknown_count}: " + ", ".join(c.unknown)
                unknown += f", … +{more}" if more else ""
            r = c.ref
            click.echo(f"{r.doctype:<28} {r.field:<22} {r.kind:<10} {c.rows:>9} {unknown}")
        total = sum(c.rows for c in counts)
        stray = sum(c.unknown_count for c in counts)
        click.echo(f"\n{len(counts)} columns, {total} rows, {stray} unknown values.")

    asyncio.run(_run())


@users_group.command("migrate-ids")
@click.option("--dry-run", is_flag=True, help="Count what would change; write nothing")
@click.option(
    "--orphans",
    type=click.Choice(["archive", "keep"]),
    default="archive",
    show_default=True,
    help="An address that names no user: give it an inactive user, or leave it",
)
@click.option("--site", default=None, help="Site name")
def users_migrate_ids(dry_run, orphans, site):
    """Give users named by an email a stable id and rewrite every place that
    holds a user (#357) - what migration 0031 does. Rerun it after an app turns
    a field holding an address into a Link to User; a second run changes nothing."""

    async def _run():
        async with _site_session(site) as (session, eng):
            conn = await session.connection()
            report = await conn.run_sync(
                lambda c: migrate_user_ids(c, dry_run=dry_run, orphans=orphans)
            )
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
        if not dry_run:  # also on a no-change rerun: retries a drop that failed
            await drop_site_caches(resolve_site(site))
        for line in summary(report):
            click.echo(line)

    asyncio.run(_run())
