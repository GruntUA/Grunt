"""Places, providers and the policy declared by hooks modules.

Hooks load once per process, for the apps of every site it serves, so each
declaration keeps its app and counts only on a site that has the app
installed. Classes are declared by path and imported on first use.
"""

import importlib
from typing import Any

from grunt.captcha.base import CaptchaPolicy, CaptchaProvider, Place
from grunt.log import log
from grunt.site.manager import site_manager

_CORE = "grunt"


def site_name() -> str | None:
    """The site being served; ``None`` outside of one."""
    try:
        return site_manager.get_active_site()
    except ValueError:
        return None


class CaptchaRegistry:
    """What the apps of this process declared, seen from the current site."""

    def __init__(self) -> None:
        self._places: dict[tuple[str, str], Place] = {}  # (app, name) -> place
        self._providers: dict[str, str] = {}  # path -> app
        self._policies: dict[str, str] = {}  # path -> app
        self._classes: dict[str, Any] = {}  # path -> class; None - would not import

    # declarations (hooks.py, see grunt.apps.consumers)

    def declare_place(self, place: Place, app: str) -> None:
        self._places[app, place.name] = place

    def declare_provider(self, path: str, app: str) -> None:
        self._providers[path] = app

    def declare_policy(self, path: str, app: str) -> None:
        self._policies[path] = app

    # the current site

    def places(self) -> list[Place]:
        """Every place on this site, the framework's first. A name belongs to
        whoever declared it first: an app cannot loosen the framework's sign-in."""
        apps = self._apps()
        here: dict[str, Place] = {}
        for (app, name), place in self._places.items():
            if app in apps:
                here.setdefault(name, place)
        return list(here.values())

    def place(self, name: str) -> Place:
        """The place *name*; ``KeyError`` when this site has none."""
        return {p.name: p for p in self.places()}[name]

    def providers(self) -> dict[str, type[CaptchaProvider]]:
        """Provider classes on this site by name; a later declaration wins."""
        classes = [self._load(path) for path in self._here(self._providers)]
        return {cls.name: cls for cls in classes if cls is not None}

    def policy(self) -> CaptchaPolicy | None:
        """This site's policy; ``None`` - no app here brings one, nothing asks.

        Raises when the app is here but its class will not import (a dependency
        is missing): that is an outage, not a site without CAPTCHA.
        """
        paths = self._here(self._policies)
        if not paths:
            return None
        if (cls := self._load(paths[-1])) is None:
            raise RuntimeError(f"CAPTCHA policy {paths[-1]} could not be loaded - see the log")
        return cls()

    # helpers

    def _apps(self) -> set[str]:
        """The framework and the apps installed on the current site."""
        site = site_name()
        return {_CORE, *(site_manager.get_installed_apps(site) if site else [])}

    def _here(self, declared: dict[str, str]) -> list[str]:
        """Paths declared by this site's apps, in order."""
        apps = self._apps()
        return [path for path, app in declared.items() if app in apps]

    def _load(self, path: str) -> Any:
        """The class at *path*, or ``None`` - logged once, the rest still work."""
        if path not in self._classes:
            module_path, _dot, attr = path.rpartition(".")
            try:
                self._classes[path] = getattr(importlib.import_module(module_path), attr)
            except Exception:
                log.exception("captcha.load_failed", path=path)
                self._classes[path] = None
        return self._classes[path]


captcha_registry = CaptchaRegistry()
