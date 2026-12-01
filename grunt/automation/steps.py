"""Registry of automation step types.

A step type is code: a handler plus the parameters an administrator fills in
for it (``params`` - ``DialogField``-shaped dicts, like ``@doc_action``'s
``fields``). The core registers its own (:mod:`grunt.automation.builtin`), an
app registers more the same way::

    @automation_step(
        "shop.reserve_stock",
        label="Reserve stock",
        params=[{"fieldname": "warehouse", "label": "Warehouse",
                 "fieldtype": "Link", "options": "Warehouse", "required": True}],
        doctypes=["Order"],
    )
    async def reserve_stock(ctx: StepContext, params: dict) -> dict | None:
        ...
        return {"message": "Reserved", "output": {"reservation": name}}

Besides a field type a param may name a ``control`` the editor offers instead:

- ``field`` - a field of the automation's document type (``fieldtypes`` narrows it);
- ``field_values`` - ``{fieldname: value}`` of the document type, or of the type
  another param names (``doctype_param``); values may be Jinja templates;
- ``doc_action`` - a document action registered for the document type.

``templatable`` marks a text param rendered as Jinja before the handler gets it.
"""

import functools
import importlib
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from grunt.i18n import _
from grunt.log import log
from grunt.metadata.dynamic_options import register_option_provider

#: ``options_source`` of ``AutomationStep.step_type``.
OPTIONS_SOURCE = "grunt.automation.step"

#: The "Wait" step - the runner pauses the run on it instead of calling a handler.
WAIT = "core.wait"
#: Units of a wait, in minutes.
WAIT_UNITS = {"Minutes": 1, "Hours": 60, "Days": 24 * 60}
DEFAULT_WAIT_UNIT = "Days"


def wait_delta(params: dict[str, Any]) -> timedelta:
    """How long a "Wait" step with *params* waits; ``StepError`` if it can't say."""
    unit = params.get("unit") or DEFAULT_WAIT_UNIT
    raw = params.get("amount")
    number = 0.0
    if raw not in (None, "") and not isinstance(raw, bool):
        try:
            number = float(str(raw).strip())
        except ValueError:
            number = 0.0
    # 1.5 is not a whole number - int() would quietly make it 1.
    amount = int(number) if number.is_integer() else 0
    if amount <= 0 or unit not in WAIT_UNITS:
        raise StepError(_("Wait: give a whole number of minutes, hours or days above zero"))
    return timedelta(minutes=amount * WAIT_UNITS[unit])


def recheck_after_wait(params: dict[str, Any]) -> bool:
    """Whether the run checks the automation's condition again after the wait
    (on unless turned off - the editor shows it ticked before it is saved)."""
    value = params.get("recheck_condition")
    return True if value is None else bool(value)


@dataclass(slots=True)
class StepContext:
    """What a step handler works with.

    ``doc`` - the document the run is about, as it is now (``None`` on a
    schedule; after a delete - as it was); ``before`` - its values before the
    save that triggered the run; ``steps`` - earlier steps' outputs by their
    1-based position (``steps[1]["name"]``); ``user`` - whom the run acts as.
    """

    automation: dict[str, Any]
    doctype: str | None
    doc: dict[str, Any] | None
    before: dict[str, Any] | None
    user: str
    trigger: str
    steps: dict[int, Any] = field(default_factory=dict)

    def template_context(self) -> dict[str, Any]:
        """What a step's Jinja templates and conditions see."""
        return {
            "doc": self.doc or {},
            "before": self.before or {},
            "doctype": self.doctype,
            "user": self.user,
            "steps": self.steps,
            "trigger": self.trigger,
        }


class StepError(Exception):
    """A step can't do its work - its message goes to the run's log as is."""


Handler = Callable[[StepContext, dict[str, Any]], Awaitable[dict[str, Any] | None]]
Validator = Callable[[dict[str, Any], str | None], Awaitable[None] | None]


@dataclass(slots=True)
class StepType:
    """A code-registered kind of step.

    ``needs_doc`` - the step works on the run's document (not offered for a
    scheduled automation). ``doctypes`` - the document types it fits
    (empty or ``["*"]`` - any). ``validate(params, doctype)`` raises on bad
    params when the automation is saved. ``trial_safe`` - a trial run may run
    it: all it does goes through the database (directly, or through the outbox
    / ``on_commit``), so the trial's rollback takes it back; a step that may
    act outside (a call to a remote server of its own) is ``False`` and a trial
    reports it as not run.
    """

    key: str
    label: str
    handler: Handler
    params: list[dict[str, Any]] = field(default_factory=list)
    description: str = ""
    needs_doc: bool = True
    doctypes: list[str] = field(default_factory=list)
    validate: Validator | None = None
    module: str = ""
    trial_safe: bool = True

    def matches(self, doctype: str | None) -> bool:
        if not doctype:
            return not self.needs_doc
        return not self.doctypes or "*" in self.doctypes or doctype in self.doctypes

    async def check(self, params: dict[str, Any], doctype: str | None) -> None:
        """Required params present, then the type's own ``validate``."""
        for spec in self.params:
            value = params.get(spec["fieldname"])
            if spec.get("required") and value in (None, "", [], {}):
                raise StepError(
                    _("Step “%(step)s”: fill in “%(param)s”")
                    % {"step": _(self.label), "param": _(spec.get("label") or spec["fieldname"])}
                )
        if self.validate is not None:
            result = self.validate(params, doctype)
            if inspect.isawaitable(result):
                await result

    def to_dict(self) -> dict[str, Any]:
        """The step type as the parameter editor needs it (labels translated)."""

        def param(spec: dict[str, Any]) -> dict[str, Any]:
            out = dict(spec)
            for key in ("label", "description"):
                if out.get(key):
                    out[key] = _(out[key])
            return out

        return {
            "key": self.key,
            "label": _(self.label),
            "description": _(self.description) if self.description else "",
            "needs_doc": self.needs_doc,
            "params": [param(p) for p in self.params],
        }


_REGISTRY: dict[str, StepType] = {}

# The core's own steps - imported by path on first use, so this registry never
# imports what registers into it.
_BUILTIN = "grunt.automation.builtin"


@functools.cache
def _load_builtin() -> None:
    importlib.import_module(_BUILTIN)


def register_step(step: StepType) -> None:
    """Register (or replace) *step* by its key."""
    if step.key in _REGISTRY:
        log.warning("automation.step_override", key=step.key, module=step.module)
    _REGISTRY[step.key] = step


def get_step(key: str) -> StepType | None:
    _load_builtin()
    return _REGISTRY.get(key)


def steps_for(doctype: str | None) -> list[StepType]:
    """Step types usable on *doctype* (``None`` - a scheduled automation)."""
    _load_builtin()
    return [s for s in _REGISTRY.values() if s.matches(doctype)]


def automation_step(
    key: str,
    *,
    label: str,
    params: list[dict[str, Any]] | None = None,
    description: str = "",
    needs_doc: bool = True,
    doctypes: list[str] | None = None,
    validate: Validator | None = None,
    trial_safe: bool = True,
) -> Callable[[Handler], Handler]:
    """Decorator: register the wrapped coroutine as an automation step type.

    The handler gets the :class:`StepContext` and the step's params (templates
    already rendered) and returns ``None`` or ``{"message": str, "output": …}``
    - ``output`` is what later steps see as ``steps[n]``. Raise
    :class:`StepError` (or any error) to fail the step.
    """

    def decorator(fn: Handler) -> Handler:
        register_step(
            StepType(
                key=key,
                label=label,
                handler=fn,
                params=list(params or []),
                description=description,
                needs_doc=needs_doc,
                doctypes=list(doctypes or []),
                validate=validate,
                module=getattr(fn, "__module__", ""),
                trial_safe=trial_safe,
            )
        )
        return fn

    return decorator


def _options() -> list[tuple[str, str]]:
    _load_builtin()
    return [(s.key, _(s.label)) for s in _REGISTRY.values()]


register_option_provider(OPTIONS_SOURCE, _options)
