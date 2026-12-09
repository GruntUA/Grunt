"""``grunt maintenance on|off|status`` - the site's read-only mode
(:mod:`grunt.site.maintenance`).

``grunt update`` turns it on with ``--source update`` for the backup, the
migrations and the restart, and off with ``off --source update`` - which
leaves a mode turned on by hand alone.
"""

import click

from grunt.cli.utils import resolve_site
from grunt.site import maintenance

_SOURCES = click.Choice(["manual", "update"])


@click.group("maintenance")
def maintenance_group() -> None:
    """Maintenance mode: the site is read-only - users see their data, nothing is saved."""


@maintenance_group.command("on")
@click.argument("message", required=False, default="")
@click.option("--site", default=None, help="Site name (default: the current one)")
@click.option(
    "--source",
    type=_SOURCES,
    default="manual",
    show_default=True,
    help="Who turns it on: by hand, or grunt update",
)
def maintenance_on(message: str, site: str | None, source: str) -> None:
    """Turn maintenance mode on; MESSAGE is shown to users (default: a generic text)."""
    site = resolve_site(site)
    state = maintenance.enable(site, message.strip(), source=source, by="cli")
    if state.source != source:
        # Turned on by hand: stays so - `off --source update` must not end it.
        click.echo(f"Maintenance mode for {site} is already on ({state.source}) - left as is.")
        return
    click.echo(f"Maintenance mode on for {site} ({source}).")


@maintenance_group.command("off")
@click.option("--site", default=None, help="Site name (default: the current one)")
@click.option(
    "--source",
    type=_SOURCES,
    default=None,
    help="Only turn off a mode of this source (grunt update: --source update)",
)
def maintenance_off(site: str | None, source: str | None) -> None:
    """Turn maintenance mode off."""
    site = resolve_site(site)
    state = maintenance.get(site)
    if state is None:
        click.echo(f"Maintenance mode is not on for {site}.")
        return
    if source is not None and state.source != source:
        click.echo(
            f"Maintenance mode for {site} was turned on {state.source} - left on "
            f"(turn it off with: grunt maintenance off --site {site})."
        )
        return
    if not maintenance.disable(site, source=source):  # changed meanwhile
        click.echo(f"Maintenance mode for {site} changed meanwhile - left as is.")
        return
    click.echo(f"Maintenance mode off for {site}.")


@maintenance_group.command("status")
@click.option("--site", default=None, help="Site name (default: the current one)")
def maintenance_status(site: str | None) -> None:
    """Show whether maintenance mode is on."""
    site = resolve_site(site)
    state = maintenance.get(site)
    if state is None:
        click.echo(f"{site}: maintenance mode off")
        return
    since, by = state.enabled_at or "?", state.by or "?"
    click.echo(f"{site}: maintenance mode ON since {since} ({state.source}, by {by})")
    if state.message:
        click.echo(f"  {state.message}")
