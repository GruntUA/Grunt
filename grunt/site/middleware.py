import time
from contextlib import nullcontext

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

from grunt.db.write_intent import READ_ONLY_METHODS, write_intent
from grunt.log import log
from grunt.metadata.compiler import clear_table_cache
from grunt.metadata.registry import get_registry
from grunt.scripting.file_scripts import FILE_CLIENT_SCRIPT_REGISTRY, _client_script_scanned
from grunt.site import maintenance
from grunt.site.manager import current_site, site_manager
from grunt.website.host import current_web_app
lazy from grunt.website.domains import canonical_path, domain_path

_STARTED_AT = time.time()

# site -> mtime of the `.reload_meta` this process has already applied
_applied: dict[str, float] = {}


async def _apply_hot_reload_if_triggered(site: str) -> None:
    """Refresh *this site's* in-memory DocType cache if `.reload_meta` was
    touched (by `grunt migrate` / `grunt doctype sync`) since this process
    last looked.

    The file is never deleted: every web process (and there are several) has
    to see it, so each one remembers the mtime it last applied. A process
    started after the touch already loaded the new definitions.

    Clearing the DocType cache makes the next lazy-load re-read the DocType's
    *stored* JSON definition (DocType table), which is the single source of
    truth for `permissions` too (edited in the Studio DocType builder,
    persisted in that blob); the compiled Tables go too, or queries would
    keep the columns of before the migration.

    Scoped explicitly to *site* (via ``get_registry(site)``) rather than the
    ambient ``current_site`` ContextVar: one process can serve several
    sites, and migrating site A must never evict site B's warm cache too.
    """
    reload_file = site_manager.sites_dir / site / ".reload_meta"
    try:
        touched = reload_file.stat().st_mtime
    except OSError:
        return
    if touched <= _applied.get(site, _STARTED_AT):
        return
    _applied[site] = touched

    get_registry(site).clear_cache()
    clear_table_cache(site)  # Tables compiled from the old definitions
    FILE_CLIENT_SCRIPT_REGISTRY.clear()
    _client_script_scanned.clear()
    log.info("site.meta_reloaded", site=site)


def _route_on_domain(request: Request, app: str) -> RedirectResponse | None:
    """On *app*'s own domain: a 301 from ``/<app>/...`` to the root address, or
    the path rewritten to where the app's page is mounted (``scope["path"]``)."""
    path = request.url.path
    if request.method in READ_ONLY_METHODS and (target := canonical_path(path, app)):
        query = request.url.query
        return RedirectResponse(target + (f"?{query}" if query else ""), status_code=301)
    routed = domain_path(path, app, request.app.router.routes, request.method)
    if routed is not None:
        request.scope["path"] = routed
        request.scope["raw_path"] = routed.encode()
    return None


class SiteContextMiddleware(BaseHTTPMiddleware):
    """Picks the request's site - and, on an app's own domain, the app served
    at the root (``web_domains`` in ``grunt.site``)."""

    async def dispatch(self, request: Request, call_next):
        # 1. Check for explicit X-Grunt-Site header
        site = request.headers.get("x-grunt-site")
        host_header = request.headers.get("host", "")
        host_name = host_header.split(":")[0] if host_header else ""

        # 2. Fallback to Host header: a site's name (as is - site names may
        # differ in case only), or an app domain of a site (lower-cased)
        web_app: str | None = None
        if not site and host_name:
            if host_name in site_manager.get_sites():
                site = host_name
            elif domain := site_manager.get_web_domains().get(host_name.lower()):
                site, web_app = domain

        # 3. Fallback to currentsite.txt when neither header matched a known site.
        if not site:
            try:
                site = site_manager.get_active_site()
            except Exception:
                log.warning("site.fallback_resolve_failed", host=request.headers.get("host", ""))

        if web_app and (redirect := _route_on_domain(request, web_app)):
            return redirect

        # 4. Set the site context var BEFORE anything below resolves a
        # per-site resource (e.g. the DocType registry) off it.
        token = current_site.set(site) if site else None
        app_token = current_web_app.set(web_app)
        # SQLite: writing requests take the write lock at BEGIN (grunt/db/write_intent.py).
        # In maintenance mode only the allowed few write (sign-in, sign-out); the
        # rest open read transactions - not to queue behind a migration's lock.
        writes = request.method not in READ_ONLY_METHODS
        allowed = False
        if site and maintenance.is_active(site):
            allowed = maintenance.path_allows_writes(request.url.path)
            writes = allowed  # the OAuth callback signs in on a GET
        # Restored after: whoever awaits the app in its own task (the tests'
        # ASGI client) must not go on taking the write lock at every BEGIN.
        try:
            with write_intent(writes):
                # 5. Hot reload: check for .reload_meta trigger (written by `grunt migrate`)
                if site:
                    await _apply_hot_reload_if_triggered(site)

                with maintenance.allow_writes() if allowed else nullcontext():
                    return await call_next(request)
        finally:
            current_web_app.reset(app_token)
            if token:
                current_site.reset(token)
