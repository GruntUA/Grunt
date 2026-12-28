"""``grunt captcha disable`` - the way back in when a CAPTCHA keeps everyone out."""

import asyncio
from collections.abc import Awaitable, Callable

import click

from grunt.apps.loader import load_external_apps
from grunt.cache.bus import drain
from grunt.captcha.registry import captcha_registry
from grunt.cli.utils import _site_session, resolve_site
from grunt.config import settings
from grunt.local import system_context
from grunt.site.manager import site_manager


@click.group("captcha")
def captcha_group() -> None:
    """CAPTCHA of the sign-in pages and public forms."""


async def _with_site(site: str | None, action: Callable[[], Awaitable[bool]]) -> bool:
    site = resolve_site(site)
    async with _site_session(site) as (session, engine), system_context(session, engine):
        # The policy is the app's: its hooks have to be loaded.
        await load_external_apps(
            None,
            bench_dir=site_manager.bench_dir,
            installed_apps=set(site_manager.get_installed_apps(site)),
        )
        done = await action()
        await session.commit()
        # Other processes drop their cached policy on a message sent after the
        # commit: the loop must not close before it is out.
        await drain()
        return done


@captcha_group.command("disable")
@click.option("--site", default=None, help="Site name (default: the current one)")
def captcha_disable(site: str | None) -> None:
    """Switch CAPTCHA off everywhere on the site."""

    async def disable() -> bool:
        try:
            policy = captcha_registry.policy()
        except RuntimeError as e:
            raise click.ClickException(
                f"{e}. Password sign-in works without CAPTCHA meanwhile."
            ) from e
        if policy is None:
            return False
        await policy.disable()
        return True

    if asyncio.run(_with_site(site, disable)):
        click.echo("CAPTCHA is off.")
        if not settings.redis_url:
            click.echo("A running server may keep the old setting for 5 minutes: restart it.")
    else:
        click.echo("CAPTCHA is not installed on this site.")
