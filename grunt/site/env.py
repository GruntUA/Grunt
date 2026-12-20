"""Per-site settings - what a site's own ``sites/<site>/.env`` says for it.

One process serves every site of a bench, so :data:`grunt.config.settings` -
read once, from ``DOTENV_PATH`` or the working directory's ``.env`` - can't hold
a value that differs per site. A multi-site ``grunt serve`` isn't even started
with one site's ``.env`` (it doesn't know which), while the CLI is: the two
would sign with different keys. So the values that must differ per site are
read here, for the context's site, the same way in the server, the worker and
the CLI:

* ``DATABASE_URL`` - :meth:`SiteManager.get_database_url`;
* ``SECRET_KEY`` - :func:`secret_key`: tokens and signed links of one site
  are worthless on another;
* ``PASSWORD_PEPPER`` - :mod:`grunt.auth.passwords`.

Each falls back to the process setting (a one-site container configured by
its environment). A site's ``.env`` is read once per process - a change takes a
restart, as for ``settings``. Anything else a site's ``.env`` sets is ignored
by a process started without it - :func:`ignored_site_settings` names those
for the health check.
"""

import functools

from grunt.config import settings
lazy from grunt.site.manager import site_manager

PER_SITE = frozenset({"DATABASE_URL", "SECRET_KEY", "PASSWORD_PEPPER"})


@functools.cache
def _site_env(site: str) -> dict[str, str]:
    return {k: v for k, v in site_manager.get_site_env(site).items() if v}


def _context_site() -> str | None:
    try:
        return site_manager.get_active_site()
    except ValueError:
        return None


def site_value(name: str, site: str | None = None) -> str | None:
    """*name* from the ``.env`` of *site* (default: the context's), or ``None``."""
    site = site or _context_site()
    return _site_env(site).get(name) if site else None


def secret_key(site: str | None = None) -> str:
    """The key that signs tokens and links for *site* (default: the context's)."""
    return site_value("SECRET_KEY", site) or settings.secret_key


def ignored_site_settings(site: str) -> list[str]:
    """Keys the site's ``.env`` sets to something other than what this process
    uses - not per-site ones, so a process started without that file (a
    multi-site ``grunt serve``) never read them."""
    ignored: list[str] = []
    for key, value in sorted(_site_env(site).items()):
        if key in PER_SITE or not hasattr(settings, key.lower()):
            continue
        current = getattr(settings, key.lower())
        if isinstance(current, bool):
            same = current == (value.strip().lower() in {"1", "true", "yes", "on"})
        else:
            same = str(current) == value
        if not same:
            ignored.append(key)
    return ignored


def clear_cache() -> None:
    """Forget the ``.env`` files read (tests that write one)."""
    _site_env.cache_clear()
