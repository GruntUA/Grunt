import json
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import dotenv
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from grunt.config import settings
from grunt.db.dialects import dialect_for
from grunt.document.serde import to_json
from grunt.log import log
from grunt.site import bench

# Context variable to hold the name of the currently active site
current_site: ContextVar[str] = ContextVar("current_site", default="")


_UNSET = object()


class SiteManager:
    """Manages multi-tenant sites and their database connections.

    Assumes sites are stored in `my-bench/sites/`.
    Each site has its own `.env` and optionally `grunt.db` (for SQLite).
    """

    def __init__(self) -> None:
        self._sites_dir: Path | None = None  # set explicitly; else the bench's sites/

        # Caches
        self.engines: dict[str, AsyncEngine] = {}
        self.session_makers: dict[str, async_sessionmaker[AsyncSession]] = {}
        self._engine_setups: list[Callable[[AsyncEngine], None]] = []
        self._primary_web_app: Any = _UNSET
        self._web_domains: dict[str, tuple[str, str]] | None = None

    def on_engine(self, setup: Callable[[AsyncEngine], None]) -> None:
        """Run *setup* on every site engine - those already made and each new one.

        How the layers above hook into engines (SQL counters, the query
        profiler) without this module knowing them: they register themselves.
        """
        self._engine_setups.append(setup)
        for engine in self.engines.values():
            setup(engine)

    @property
    def bench_dir(self) -> Path:
        """The bench directory (:mod:`grunt.site.bench`)."""
        return bench.bench_dir()

    @bench_dir.setter
    def bench_dir(self, path: Path) -> None:
        bench.set_bench_dir(path)

    @property
    def sites_dir(self) -> Path:
        """``sites/`` of the bench - or the directory set explicitly."""
        return self._sites_dir if self._sites_dir is not None else self.bench_dir / "sites"

    @sites_dir.setter
    def sites_dir(self, path: Path) -> None:
        self._sites_dir = path

    def get_sites(self) -> list[str]:
        """List all valid site directories in the bench."""
        if not self.sites_dir.exists():
            return []
        sites = []
        for d in self.sites_dir.iterdir():
            if d.is_dir() and not d.name.startswith(".") and (d / "grunt.site").exists():
                sites.append(d.name)
        return sites

    def get_site_config(self, site_name: str) -> dict[str, Any]:
        """Return a site's ``grunt.site`` config (empty if missing/unreadable)."""
        site_file = self.sites_dir / site_name / "grunt.site"
        if not site_file.exists():
            return {}
        try:
            return json.loads(site_file.read_text())
        except (OSError, ValueError) as exc:
            log.error("site_manager.config_read_error", site=site_name, error=str(exc))
            return {}

    def get_installed_apps(self, site_name: str) -> list[str]:
        """Return the ``installed_apps`` list from a site's ``grunt.site`` config."""
        return list(self.get_site_config(site_name).get("installed_apps", []))

    def get_primary_web_app(self) -> str | None:
        """App whose www/ pages mount at the site root (``primary_web_app`` in
        ``grunt.site``), or ``None`` - then every app's pages live under
        ``/{app_name}/...``.

        Routes are mounted once per process, so this is bench-wide: the first
        site (by name) that sets it wins, and a disagreeing site is logged.
        Cached - changing it needs a restart anyway.
        """
        if self._primary_web_app is not _UNSET:
            return self._primary_web_app
        primary: str | None = None
        for site in sorted(self.get_sites()):
            config = self.get_site_config(site)
            app = config.get("primary_web_app")
            if not app:
                continue
            if app not in config.get("installed_apps", []):
                log.warning("site_manager.primary_web_app.not_installed", site=site, app=app)
            elif primary is None:
                primary = app
            elif primary != app:
                log.warning(
                    "site_manager.primary_web_app.conflict", site=site, app=app, holder=primary
                )
        self._primary_web_app = primary
        return primary

    def get_web_domains(self) -> dict[str, tuple[str, str]]:
        """``host -> (site, app)`` from every site's ``web_domains`` in
        ``grunt.site`` (``{"opendata.example.org": "opendata"}``): a request to
        that host is served by *site* with *app*'s www pages at the root.

        A domain whose app isn't installed on the site, that names a site
        itself or that another site already claims is skipped (and logged).
        Cached - like ``primary_web_app``, a change needs a restart.
        """
        if self._web_domains is not None:
            return self._web_domains
        sites = sorted(self.get_sites())
        site_hosts = {s.lower() for s in sites}  # hosts are matched lower-cased
        domains: dict[str, tuple[str, str]] = {}
        for site in sites:
            config = self.get_site_config(site)
            raw = config.get("web_domains") or {}
            if not isinstance(raw, dict):
                log.warning("site_manager.web_domains.invalid", site=site)
                continue
            for host, app in raw.items():
                host = str(host).strip().lower()
                if not host:  # would catch every request without a Host header
                    log.warning("site_manager.web_domains.empty_host", site=site, app=app)
                elif app not in config.get("installed_apps", []):
                    log.warning(
                        "site_manager.web_domains.not_installed", site=site, host=host, app=app
                    )
                elif host in site_hosts:
                    log.warning("site_manager.web_domains.is_a_site", site=site, host=host)
                elif host in domains:
                    log.warning(
                        "site_manager.web_domains.conflict",
                        site=site,
                        host=host,
                        holder=domains[host][0],
                    )
                else:
                    domains[host] = (site, app)
        self._web_domains = domains
        return domains

    def domain_apps(self, site: str) -> dict[str, str]:
        """``app -> host`` - the apps of *site* that have a domain of their own."""
        return {app: host for host, (s, app) in self.get_web_domains().items() if s == site}

    def get_all_installed_apps(self) -> set[str]:
        """Return the union of apps installed across every site in the bench.

        Used at startup to decide which external apps' code should load: an app
        that is not installed on any site must not have its hooks, controllers,
        or startup tasks run.
        """
        installed: set[str] = set()
        for site in self.get_sites():
            installed.update(self.get_installed_apps(site))
        return installed

    def read_site_env(self, site_name: str) -> dict:
        """Read .env for a given site; a missing file is empty, an unreadable
        one raises - for a caller that caches what it read."""
        env_path = self.sites_dir / site_name / ".env"
        if not env_path.exists():
            return {}
        return dotenv.dotenv_values(env_path)

    def get_site_env(self, site_name: str) -> dict:
        """Read .env for a given site (empty, logged, when it cannot be read)."""
        try:
            return self.read_site_env(site_name)
        except Exception as e:
            log.error("site_manager.env_read_error", site=site_name, error=str(e))
            return {}

    def get_database_url(self, site_name: str) -> str:
        """Get the database URL for the site."""
        env_vars = self.get_site_env(site_name)
        db_url = env_vars.get("DATABASE_URL", "")

        if db_url:
            return dialect_for(db_url).resolve_url(db_url, self.sites_dir / site_name)

        # Fallback to local sqlite db in the site folder
        site_db_path = (self.sites_dir / site_name / "grunt.db").resolve()
        return f"sqlite+aiosqlite:///{site_db_path}"

    def get_engine(self, site_name: str) -> AsyncEngine:
        """Get or create an SQLAlchemy AsyncEngine for the site."""
        if site_name not in self.engines:
            db_url = self.get_database_url(site_name)

            dialect = dialect_for(db_url)
            engine_kwargs: dict[str, Any] = {
                "echo": settings.database_echo,
                "pool_pre_ping": True,
                **dialect.engine_kwargs(),
            }
            if connect_args := dialect.connect_args(db_url):
                engine_kwargs["connect_args"] = {
                    **engine_kwargs.get("connect_args", {}),
                    **connect_args,
                }
            # to_json: документи тримають date/Decimal, а типовий json.dumps їх не вміє
            engine = create_async_engine(db_url, json_serializer=to_json, **engine_kwargs)
            dialect.setup_engine(engine)
            for setup in self._engine_setups:
                setup(engine)

            self.engines[site_name] = engine
            self.session_makers[site_name] = async_sessionmaker(
                engine, class_=AsyncSession, expire_on_commit=False
            )
            # Safe logging: avoid logging password
            safe_url = db_url.split("@")[-1] if "@" in db_url else db_url
            log.debug("site_manager.engine_created", site=site_name, db_url=safe_url)

        return self.engines[site_name]

    def get_session_maker(self, site_name: str) -> async_sessionmaker[AsyncSession]:
        """Get the session maker for the site."""
        self.get_engine(site_name)  # Ensure it exists
        return self.session_makers[site_name]

    def get_active_site(self) -> str:
        """Get the current active site from the ContextVar."""
        site = current_site.get()
        if not site:
            # Fallback for CLI or single-site test setups
            current_site_file = self.sites_dir / "currentsite.txt"
            if current_site_file.exists():
                site = current_site_file.read_text().strip()
                if site:
                    return site
            raise ValueError("No active site set in context and no currentsite.txt found.")
        return site


site_manager = SiteManager()


#: Key of a process with no ambient site at all (see :func:`site_cache_key`).
NO_SITE_KEY = "__no_site__"


def site_cache_key() -> str:
    """The site per-site caches (DocType registry, compiled tables) are keyed by:
    the context's site, else the active one, else :data:`NO_SITE_KEY`."""
    site = current_site.get()
    if site:
        return site
    try:
        return site_manager.get_active_site()
    except Exception:
        return NO_SITE_KEY
