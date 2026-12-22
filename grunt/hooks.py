"""Hook registry - event-driven extensibility for Grunt apps.

This module owns hook *registration* and *dispatch* only. The document event
bus that fans a lifecycle event out to framework subsystems (Server Scripts,
backlink sync, notification rules, assignment rules) lives in
:mod:`grunt.events`; its ``fire()`` calls :func:`dispatch` here first.

Usage in app hooks.py:

    from grunt.hooks import on, on_doc

    @on("after_save", priority=5)
    async def global_hook(doctype, doc, user, **kwargs):
        ...

    @on_doc("SalesOrder", "after_submit")
    async def specific_hook(doc, user, **kwargs):
        ...

    # A hook that changes a value (see pipe()): return the new one, or None
    @on_doc("SalesInvoice", "after_pdf")
    async def sign(pdf: bytes, doc, print_format, **kwargs) -> bytes:
        return add_signature(pdf, doc)

    # Or define as a dictionary:
    doc_events = {
        "SalesOrder": {
            "after_save": [
                {"handler": "my_app.tasks.on_save", "priority": 1}
            ]
        }
    }
"""

import functools
import importlib
import inspect
from collections import defaultdict
from collections.abc import Callable
from typing import Any, TypedDict

from grunt.errors import APIError, ApplicationError
from grunt.log import log


class HookDefinition(TypedDict):
    handler: Callable[..., Any]
    priority: int


# Events whose hooks fail closed: a hook that raises fails the call. An
# ``after_read`` hook may mask a secret or a hidden value - skipping it on an
# error would send the value out unmasked - and a ``before_read`` hook may
# refuse the read (raise ``APIError``).
STRICT_EVENTS: frozenset[str] = frozenset({"before_read", "after_read"})

# Global event hooks: event -> [HookDefinition]
HOOK_REGISTRY: dict[str, list[HookDefinition]] = defaultdict(list)

# DocType specific hooks: doctype -> event -> [HookDefinition]
DOC_EVENT_REGISTRY: dict[str, dict[str, list[HookDefinition]]] = defaultdict(
    lambda: defaultdict(list)
)


def on(event: str, priority: int = 10) -> Callable:
    """Decorator to register a global hook for an event."""

    def decorator(fn: Callable) -> Callable:
        HOOK_REGISTRY[event].append({"handler": fn, "priority": priority})
        HOOK_REGISTRY[event].sort(key=lambda x: x["priority"])
        log.debug("hook.registered", event_name=event, fn=fn.__qualname__, priority=priority)
        return fn

    return decorator


def on_doc(doctype: str, event: str, priority: int = 10) -> Callable:
    """Decorator to register a DocType-specific hook."""

    def decorator(fn: Callable) -> Callable:
        DOC_EVENT_REGISTRY[doctype][event].append({"handler": fn, "priority": priority})
        DOC_EVENT_REGISTRY[doctype][event].sort(key=lambda x: x["priority"])
        log.debug(
            "hook.doc_registered",
            doctype=doctype,
            event_name=event,
            fn=fn.__qualname__,
            priority=priority,
        )
        return fn

    return decorator


async def dispatch(**kwargs: Any) -> None:
    """Run every registered hook for ``kwargs["event"]``.

    Global hooks (:func:`on`) first, then DocType-specific hooks
    (:func:`on_doc` / ``doc_events``) with the wildcard ``"*"`` DocType before
    the concrete one. This is the hook-registry half of the document event
    bus; the subsystem pipeline lives in :func:`grunt.events.fire`, which
    calls this first (``event`` is already present in ``kwargs``).

    Best-effort per handler: an exception is logged and the rest still run -
    except for :data:`STRICT_EVENTS` (the read events), where it is logged and
    raised, so the read fails instead of going out unmasked or unrefused.
    """
    event = kwargs["event"]
    strict = event in STRICT_EVENTS
    for hook in HOOK_REGISTRY.get(event, []):
        await _call_hook(hook["handler"], event, strict=strict, **kwargs)

    doctype = kwargs.get("doctype")
    if not doctype:
        return

    if "*" in DOC_EVENT_REGISTRY:
        for hook in DOC_EVENT_REGISTRY["*"].get(event, []):
            await _call_hook(hook["handler"], f"*:{event}", strict=strict, **kwargs)

    if doctype in DOC_EVENT_REGISTRY:
        for hook in DOC_EVENT_REGISTRY[doctype].get(event, []):
            await _call_hook(hook["handler"], f"{doctype}:{event}", strict=strict, **kwargs)


async def pipe(
    event: str,
    name: str,
    value: Any,
    /,
    *,
    check: Callable[[Any, Callable], None] | None = None,
    **kwargs: Any,
) -> Any:
    """Pass *value* through every hook registered for *event*, in order.

    The same order as :func:`dispatch` - global hooks, then the wildcard
    ``"*"`` DocType, then ``kwargs["doctype"]`` (when given). Each hook gets
    *value* as the keyword *name* (with ``event`` and *kwargs*) and returns the
    new value, or ``None`` to leave it as it is. Fails closed: a hook that
    raises fails the call - the value it was to change (a signature, a
    watermark) must not go out without it. *check*, when given, is called with
    each new value and the hook that returned it, before the next hook sees it:
    it raises to reject a value of the wrong kind.
    """
    doctype = kwargs.get("doctype")
    hooks = list(HOOK_REGISTRY.get(event, []))
    if doctype:
        hooks += DOC_EVENT_REGISTRY.get("*", {}).get(event, [])
        hooks += DOC_EVENT_REGISTRY.get(doctype, {}).get(event, [])
    for hook in hooks:
        fn = hook["handler"]
        args = {"event": event, **kwargs, name: value}
        accepted = _accepted(fn)
        if accepted is not None:
            args = {k: v for k, v in args.items() if k in accepted}
        try:
            result = fn(**args)
            if inspect.isawaitable(result):
                result = await result
        except Exception:
            log.exception("hook.error", hook_event=event, fn=getattr(fn, "__qualname__", str(fn)))
            raise
        if result is not None:
            if check is not None:
                check(result, fn)
            value = result
    return value


@functools.cache
def _accepted(fn: Callable) -> frozenset[str] | None:
    """The keyword arguments *fn* takes - ``None`` when it takes any (``**kwargs``)."""
    try:
        params = inspect.signature(fn).parameters.values()
    except TypeError, ValueError:
        return None
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return None
    return frozenset(
        p.name
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    )


async def _call_hook(fn: Callable, event_name: str, *, strict: bool = False, **kwargs: Any) -> None:
    # A handler without **kwargs gets only what it names - an event gaining an
    # argument (``before`` on after_update) doesn't break it.
    accepted = _accepted(fn)
    if accepted is not None:
        kwargs = {k: v for k, v in kwargs.items() if k in accepted}
    try:
        if inspect.iscoroutinefunction(fn):
            await fn(**kwargs)
        else:
            fn(**kwargs)
    except APIError, ApplicationError:
        if strict:
            raise  # a refusal (``before_read`` saying 403), not a fault
        log.exception("hook.error", hook_event=event_name, fn=getattr(fn, "__qualname__", str(fn)))
    except Exception:
        log.exception("hook.error", hook_event=event_name, fn=getattr(fn, "__qualname__", str(fn)))
        if strict:
            raise


def register_doc_events(events: dict[str, dict[str, str | list[str | dict]]]) -> None:
    """Register hooks from a dictionary (e.g. from app's hooks.py).

    Format:
    {
        "DocType": {
            "event": ["path.to.function", {"handler": "path", "priority": 1}]
        }
    }
    """
    for doctype, event_map in events.items():
        for event, handlers in event_map.items():
            if isinstance(handlers, (str, dict)):
                handlers = [handlers]

            for item in handlers:
                path = item if isinstance(item, str) else item.get("handler")
                priority = 10 if isinstance(item, str) else item.get("priority", 10)

                try:
                    if not path:
                        continue
                    module_path, func_name = path.rsplit(".", 1)
                    module = importlib.import_module(module_path)
                    fn = getattr(module, func_name)
                    DOC_EVENT_REGISTRY[doctype][event].append({"handler": fn, "priority": priority})
                    DOC_EVENT_REGISTRY[doctype][event].sort(key=lambda x: x["priority"])
                except (ImportError, AttributeError, ValueError) as e:
                    log.warning(
                        "hook.register_failed",
                        path=path,
                        doctype=doctype,
                        hook_event=event,
                        error=str(e),
                    )


def clear() -> None:
    """Clear all registered hooks (useful for tests)."""
    HOOK_REGISTRY.clear()
    DOC_EVENT_REGISTRY.clear()
