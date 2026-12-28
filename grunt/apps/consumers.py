"""Hook-key consumers - the registry that maps a name in an app's ``hooks.py``
to the code that acts on it.

An app's ``hooks.py`` is just a module with well-known module-level names
(``doc_events``, ``scheduler_events``, ``io_exporters``, ...). For each name
that a hooks module defines, :func:`grunt.apps.loader._apply_hooks_module`
looks it up here and calls the registered consumer. Adding a new kind of hook
means registering one consumer with :func:`consumer` - never editing the app
loader's control flow.

The framework itself ("app zero", :mod:`grunt.core_hooks`) is loaded through
this exact path.
"""

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from grunt.actions import load_app_doc_actions
from grunt.auth.providers.declarations import declare as declare_auth_provider
from grunt.captcha.base import Place
from grunt.captcha.registry import captcha_registry
from grunt.document.guards import register_write_guard
from grunt.document.registry import document_registry
from grunt.document.tree import register_tree_title_resolver
from grunt.hooks import register_doc_events
from grunt.io.exporters.registry import register_exporter
from grunt.io.importers.registry import register_importer
from grunt.log import log
from grunt.middleware.rate_limit import register_path_limit
from grunt.scripting.file_scripts import register_doctype_js
from grunt.tasks.scheduler import register_scheduler_events
from grunt.website.router import (
    register_context_processor,
    register_page_resolver,
    register_sitemap_source,
    website_registry,
)
lazy from grunt.document.sidebar import SidebarSection, register_sidebar_section
lazy from grunt.integrations.field_sources import register_field_sources
lazy from grunt.notification.channels import register_channel
lazy from grunt.notification.events import register_event
lazy from grunt.permissions.perms import register_perm


@dataclass(frozen=True, slots=True)
class LoadContext:
    """Everything a consumer might need about the app being loaded.

    ``app_dir`` is the *outer* app directory (``bench/apps/<name>`` for an
    external app, the ``grunt/`` package dir for app zero). ``fastapi_app`` is
    ``None`` when loading happens before the ASGI app exists (e.g. app zero at
    import time).
    """

    app_name: str
    app_dir: Path
    fastapi_app: FastAPI | None = None
    module: str = ""  # the hooks module being applied (``idoc.hooks``)


ConsumerFn = Callable[[Any, "LoadContext"], Awaitable[None] | None]


@dataclass(frozen=True, slots=True)
class HookConsumer:
    key: str
    apply: ConsumerFn


# hook-key -> consumer. Insertion order is the order consumers run for a
# module, so keep registration order meaningful (registry mutations before
# anything that reads the registry).
HOOK_CONSUMERS: dict[str, HookConsumer] = {}


def consumer(key: str) -> Callable[[ConsumerFn], ConsumerFn]:
    """Register the consumer for a hooks.py module-level name."""

    def decorator(fn: ConsumerFn) -> ConsumerFn:
        HOOK_CONSUMERS[key] = HookConsumer(key, fn)
        return fn

    return decorator


def _resolve(path: str) -> Any:
    module_path, attr = path.rsplit(".", 1)
    return getattr(importlib.import_module(module_path), attr)


# Consumers - one per recognised hooks.py name. Keep imports lazy so importing
# this module stays cheap and cycle-free.


@consumer("doc_events")
def _doc_events(value: dict, ctx: LoadContext) -> None:
    register_doc_events(value)


@consumer("doctype_js")
def _doctype_js(value: dict[str, str | list[str]], ctx: LoadContext) -> None:
    """Client scripts (paths relative to the app dir) for other apps' DocTypes.

    ``{"Sales Order": "public/sales_order.js", "*": ["public/every_form.js"]}``
    - "*" adds the script to every DocType's form.
    """
    for doctype, paths in value.items():
        for path in [paths] if isinstance(paths, str) else paths:
            register_doctype_js(ctx.app_name, doctype, ctx.app_dir / path)


@consumer("write_guards")
def _write_guards(value: list[str], ctx: LoadContext) -> None:
    for path in value:
        register_write_guard(_resolve(path))


@consumer("auth_providers")
def _auth_providers(value: list[str], ctx: LoadContext) -> None:
    """``["my_app.auth.TelegramProvider"]`` - provider classes, imported on first use."""
    for path in value:
        declare_auth_provider(path)


@consumer("captcha_places")
def _captcha_places(value: list[Place], ctx: LoadContext) -> None:
    """``[Place("appeal", ...)]`` - actions that may ask for a CAPTCHA first."""
    for place in value:
        captcha_registry.declare_place(place, ctx.app_name)


@consumer("captcha_providers")
def _captcha_providers(value: list[str], ctx: LoadContext) -> None:
    """``["my_app.captcha.MyProvider"]`` - provider classes, imported on first use."""
    for path in value:
        captcha_registry.declare_provider(path, ctx.app_name)


@consumer("captcha_policy")
def _captcha_policy(value: str, ctx: LoadContext) -> None:
    """``"my_app.captcha.Policy"`` - which provider and mode apply at a place."""
    captcha_registry.declare_policy(value, ctx.app_name)


@consumer("rate_limits")
def _rate_limits(value: dict[str, int], ctx: LoadContext) -> None:
    """``{"/api/v1/method/app.api.x": 300}`` - own per-IP limit/minute for a path."""
    for path, limit in value.items():
        register_path_limit(path, limit)


@consumer("override_doctype_class")
def _override_doctype_class(value: dict, ctx: LoadContext) -> None:
    document_registry.register_overrides(value, app=ctx.app_name)


@consumer("doctype_mixins")
def _doctype_mixins(value: dict[str, str | list[str]], ctx: LoadContext) -> None:
    """``{"Asset": ["crystal_finance.asset.AssetCF"]}`` - classes added in front of
    another app's controller (see :class:`grunt.document.registry.DocumentRegistry`)."""
    document_registry.register_mixins(value, app=ctx.app_name)


@consumer("scheduler_events")
def _scheduler_events(value: dict, ctx: LoadContext) -> None:
    register_scheduler_events(value)


@consumer("field_sources")
def _field_sources(value: dict, ctx: LoadContext) -> None:
    """``{"Employee": {"position": "suggest"}}`` - see grunt.integrations.field_sources."""
    register_field_sources(ctx.app_name, value, part=ctx.module)


@consumer("io_exporters")
def _io_exporters(value: list, ctx: LoadContext) -> None:
    for exp in value:
        register_exporter(exp)
        log.info("io.exporter.registered", id=exp.id, app=ctx.app_name)


@consumer("io_importers")
def _io_importers(value: list, ctx: LoadContext) -> None:
    for imp in value:
        register_importer(imp)
        log.info("io.importer.registered", id=imp.id, app=ctx.app_name)


@consumer("website_templates")
def _website_templates(value: list[str], ctx: LoadContext) -> None:
    """Template dirs (relative to the app dir) searched before the core ones."""
    for path in value:
        website_registry.add_template_dir(ctx.app_dir / path)


@consumer("website_globals")
def _website_globals(value: dict[str, str], ctx: LoadContext) -> None:
    for name, path in value.items():
        website_registry.add_global(name, _resolve(path))


@consumer("website_context")
def _website_context(value: list[str], ctx: LoadContext) -> None:
    for path in value:
        register_context_processor(_resolve(path))


@consumer("website_resolvers")
def _website_resolvers(value: list[str], ctx: LoadContext) -> None:
    for path in value:
        register_page_resolver(_resolve(path))


@consumer("website_sitemap")
def _website_sitemap(value: list[str], ctx: LoadContext) -> None:
    for path in value:
        try:
            register_sitemap_source(_resolve(path))
        except Exception as e:
            log.warning("website.sitemap.source_error", app=ctx.app_name, source=path, error=str(e))


@consumer("tree_title_resolvers")
def _tree_title_resolvers(value: dict[str, str], ctx: LoadContext) -> None:
    for doctype, path in value.items():
        try:
            register_tree_title_resolver(doctype, _resolve(path))
            log.debug("tree.title_resolver.registered", doctype=doctype, app=ctx.app_name)
        except Exception as e:
            log.warning("tree.title_resolver.error", doctype=doctype, handler=path, error=str(e))


@consumer("doc_actions")
def _doc_actions(value: list[str], ctx: LoadContext) -> None:
    load_app_doc_actions(list(value), app=ctx.app_name)


@consumer("mcp_tools")
def _mcp_tools(value: list[str], ctx: LoadContext) -> None:
    # Each path names a function decorated with ``@mcp_tool`` - importing it registers it.
    for path in value:
        try:
            _resolve(path)
            log.debug("mcp.tool.loaded", handler=path, app=ctx.app_name)
        except Exception as e:
            log.warning("mcp.tool.error", handler=path, app=ctx.app_name, error=str(e))


@consumer("notification_channels")
def _notification_channels(value: list[str], ctx: LoadContext) -> None:
    """``["my_app.sms.SmsChannel"]`` - :class:`grunt.notification.channels.Channel` classes."""
    for path in value:
        try:
            register_channel(path)
            log.debug("notification.channel.registered", channel=path, app=ctx.app_name)
        except Exception as e:
            log.warning("notification.channel.error", channel=path, app=ctx.app_name, error=str(e))


@consumer("notification_events")
def _notification_events(value: list[dict[str, Any]], ctx: LoadContext) -> None:
    """``[{"key": "my_app.order.paid", "label": "Order paid", "doctype": "Order",
    "variables": ["amount"]}]`` - code events an app triggers (``grunt.notification.events``)."""
    for spec in value:
        try:
            register_event(
                spec["key"],
                spec.get("label") or spec["key"],
                doctype=spec.get("doctype"),
                description=spec.get("description") or "",
                variables=spec.get("variables") or (),
            )
        except Exception as e:
            log.warning("notification.event.error", spec=spec, app=ctx.app_name, error=str(e))


@consumer("permissions")
def _permissions(value: list[dict[str, Any]], ctx: LoadContext) -> None:
    """``[{"name": "inventory.manage_assets", "label": "Manage assets"}]`` - what the
    app's code checks with ``has_perm`` / ``@whitelist(perm=...)`` (grunt.permissions.perms)."""
    for spec in value:
        try:
            register_perm(
                spec["name"],
                spec.get("label") or spec["name"],
                description=spec.get("description") or "",
                app=ctx.app_name,
            )
        except Exception as e:
            log.warning("permissions.register_error", spec=spec, app=ctx.app_name, error=str(e))


@consumer("sidebar_sections")
def _sidebar_sections(value: list[dict[str, Any]], ctx: LoadContext) -> None:

    for spec in value:
        try:
            register_sidebar_section(
                SidebarSection(
                    name=spec["name"],
                    label=spec.get("label") or spec["name"],
                    method=_resolve(spec["method"]),
                    doctypes=tuple(spec.get("doctypes") or ()),
                    roles=tuple(spec.get("roles") or ()),
                    app=ctx.app_name,
                    placement=spec.get("placement") or "section",
                    order=int(spec.get("order", 50)),
                )
            )
            log.debug("sidebar.section.registered", section=spec["name"], app=ctx.app_name)
        except Exception as e:
            log.warning(
                "sidebar.section.error", section=spec.get("name"), app=ctx.app_name, error=str(e)
            )
