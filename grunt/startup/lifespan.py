"""ASGI lifespan - everything that happens on server startup and shutdown.

Kept out of :mod:`grunt.main` so the entry point stays a thin assembly of
``FastAPI(...)`` + middleware + route wiring. The startup sequence:

1. configure logging, load validators
2. bring every site up (search index table, DocType *names* only - full
   definitions and schema sync are `grunt migrate`'s job, not boot's); a
   full-text index out of step is filled later, in the background
3. load external apps installed on at least one site
4. the cache-invalidation listener, the task broker, the scheduler (fires
   jobs only in the leader process), the perf-stats flush loop and the
   search index backfill

Steps 1–3 are :func:`boot`, which the task worker runs too.
"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from grunt.apps.loader import load_external_apps
from grunt.auth.current import user_context
from grunt.cache import bus
from grunt.config import settings
from grunt.db.api import GruntDB
from grunt.db.dialects import dialect_for
from grunt.db.maintenance_guard import enable_guard_for_process
from grunt.geo.doctypes.Language.language import Language
from grunt.i18n import translation_service
from grunt.log import log
from grunt.logging_config import configure_logging
from grunt.metadata.registry import doctype_registry
from grunt.monitoring import perf
from grunt.site import maintenance
from grunt.site.env import check_secret_keys
from grunt.site.manager import current_site, site_manager
from grunt.startup.validators import load_validators
from grunt.tasks.broker import broker
from grunt.tasks.scheduler import start_scheduler, stop_scheduler
from grunt.utils.aio import cancel_and_wait
from grunt.utils.redis import shared
lazy from grunt.site.maintenance_api import watch_maintenance

_db = GruntDB()  # stateless: reads through the context's session


def _configure() -> None:
    configure_logging(
        bench_dir=site_manager.bench_dir,
        site_names=site_manager.get_sites(),
        log_level=settings.log_level,
        log_to_file=settings.log_to_file,
        debug=settings.debug,
        rich_tracebacks=settings.log_rich_tracebacks,
    )
    log.info("grunt.startup", version="0.1.0")
    load_validators()


# A site that meets a locked database at boot (SQLite: another process starting
# at the same time, beyond its busy timeout) is retried; still locked, boot fails.
SITE_STARTUP_ATTEMPTS = 5
SITE_STARTUP_RETRY_DELAY = 5.0  # seconds


async def _bring_up_site(site: str) -> None:
    eng = site_manager.get_engine(site)
    maker = site_manager.get_session_maker(site)

    # Full-text search index table (DDL, not Alembic). Filling an
    # index found out of step is left to backfill_search_indexes().
    from grunt.search.service import search_index_service

    await search_index_service.ensure_table(eng, backfill=False)

    async with maker() as session:
        # Only names - for both core and user-created DocTypes. Full
        # definitions load lazily on first `doctype_registry.get()`.
        # All schema/definition merging (core JSON -> DB) happens
        # exclusively via `grunt migrate`, never at boot.
        await doctype_registry.prefetch_names(session)
        await session.commit()


def _is_locked(site: str, exc: BaseException) -> bool:
    """*exc* is the site's database refusing a lock (see ``Dialect.is_locked``)."""
    try:
        return dialect_for(site_manager.get_engine(site)).is_locked(exc)
    except Exception:  # no engine / unknown backend - not a lock
        return False


async def _bring_up_sites() -> None:
    """Bring every site up; raise when one still meets a locked database.

    A process that goes on without a site's DocType names serves nothing of
    it and fails every task ("DocType … not found") - it ran so for days once,
    after a startup that met a locked database. A lock passes: it is retried,
    and if it outlasts the retries the boot fails, so the supervisor (systemd
    ``Restart=always``) starts the process again. Any other error is the
    site's own (a damaged database, a server down): it is logged and the other
    sites come up - one broken site must not take them all down.
    """
    sites = site_manager.get_sites()
    if not sites:
        log.warning("grunt.startup.no_sites")

    for site in sites:
        token = current_site.set(site)
        try:
            log.info("grunt.site.startup", site=site)
            for attempt in range(1, SITE_STARTUP_ATTEMPTS + 1):
                try:
                    await _bring_up_site(site)
                    break
                except Exception as e:
                    if not _is_locked(site, e):
                        log.error("grunt.site.startup_error", site=site, error=str(e))
                        break
                    if attempt == SITE_STARTUP_ATTEMPTS:
                        log.error("grunt.site.startup_error", site=site, error=str(e))
                        raise RuntimeError(f"site {site} failed to start: {e}") from e
                    log.warning(
                        "grunt.site.startup_retry", site=site, attempt=attempt, error=str(e)
                    )
                    await asyncio.sleep(SITE_STARTUP_RETRY_DELAY)
        finally:
            current_site.reset(token)


async def backfill_search_indexes() -> None:
    """Fill every site's full-text search index found out of step at boot.

    Runs as a background task once the process is up (web server and task
    worker alike): a full refill on a large site takes minutes, and the server
    must not keep its port closed for them. Until it ends, that site's searches
    find only what is indexed so far; the search UI shows the progress
    (``search_index_status``). Only one process fills a site at a time (see
    ``SqliteFts5.backfill``).
    """
    from grunt.search.service import search_index_service

    pending = site_manager.get_sites()
    while pending:
        waiting = []
        for site in pending:
            # A read-only site waits (the fill writes); the others go on meanwhile.
            if maintenance.is_active(site):
                waiting.append(site)
                continue
            token = current_site.set(site)
            try:
                await search_index_service.backfill(site_manager.get_engine(site))
            except maintenance.MaintenanceModeError:
                waiting.append(site)  # the mode began during the fill: go on after it
            except Exception as e:  # noqa: BLE001 - retried at the next start
                log.warning("search_index.backfill_failed", site=site, error=str(e))
            finally:
                current_site.reset(token)
        pending = waiting
        if pending:
            await asyncio.sleep(maintenance.POLL_INTERVAL)


async def _seed_supported_languages() -> None:
    """Widen the i18n language negotiator from active ``geo.Language`` rows and
    set the fallback language from ``SystemSettings.language``.

    Best-effort and union across sites - the accepted-language set is a single
    process-global (as is the default: last site wins). ``en``/``uk`` stay
    supported even if the table is empty or absent (fresh install).
    """
    codes: set[str] = set()
    for site in site_manager.get_sites():
        token = current_site.set(site)
        try:
            maker = site_manager.get_session_maker(site)
            async with maker() as session, user_context(session):
                translation_service.set_default(
                    await _db.get_single_value("SystemSettings", "language")
                )
                rows = await _db.get_all(
                    Language,
                    filters={"is_active": True},
                    fields=["code", "native_name"],
                    limit=None,
                )
            codes.update(r.code for r in rows if r.get("code"))
            translation_service.set_language_names(
                {r.code: r.get("native_name") or "" for r in rows if r.get("code")}
            )
        except Exception as e:  # noqa: BLE001 - table may not exist yet
            log.debug("i18n.seed_languages_skipped", site=site, error=str(e))
        finally:
            current_site.reset(token)

    if codes:
        translation_service.set_supported(codes)


async def boot(app: FastAPI | None = None) -> None:
    """Everything a process needs before it can touch documents: logging,
    sites, the DocType registry, installed apps. Shared by the web server
    (``lifespan``) and the task worker (``grunt.tasks.worker``)."""
    _configure()
    check_secret_keys()
    await _bring_up_sites()

    # Only apps installed on at least one site are loaded - an app present in
    # apps/ but installed nowhere stays dormant (its hooks, controllers and
    # startup tasks must not act on sites that never opted in).
    await load_external_apps(
        app,
        bench_dir=site_manager.bench_dir,
        installed_apps=site_manager.get_all_installed_apps(),
    )

    await _seed_supported_languages()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await boot(app)
    # Maintenance mode: no writes from this process from now on. After boot -
    # `grunt update` restarts the server with the mode still on, and boot writes.
    enable_guard_for_process()
    bus.start()
    await broker.startup()
    await start_scheduler()
    perf_flush = asyncio.create_task(perf.run_flush_loop())
    search_backfill = asyncio.create_task(backfill_search_indexes())
    maintenance_watch = asyncio.create_task(watch_maintenance())

    yield

    # Shutdown
    await cancel_and_wait(maintenance_watch)
    await cancel_and_wait(search_backfill)
    await cancel_and_wait(perf_flush)
    await stop_scheduler()
    await broker.shutdown()
    await bus.stop()

    await shared.aclose()
    for eng in site_manager.engines.values():
        await eng.dispose()
    log.info("grunt.shutdown")
