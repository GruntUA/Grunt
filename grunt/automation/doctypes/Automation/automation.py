"""Controller for the ``Automation`` DocType - checks the trigger and every
step when the rule is saved, so a typo is caught here, not in a run."""

import json
from datetime import datetime
from typing import Any, NoReturn

from grunt.automation.doctypes.AutomationStep.automation_step import AutomationStep
from grunt.automation.expressions import syntax_error, template_errors
from grunt.automation.scheduler import DATE_TRIGGERS, next_run
from grunt.automation.steps import StepError, get_step
from grunt.document.base import SYS_FIELDS, Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.metadata.registry import doctype_registry

SCHEDULE = "Schedule"
# A date trigger may count from these too.
_SYSTEM_DATES = {"created_at", "modified_at"}


def _invalid(message: str) -> NoReturn:
    throw(message, "VALIDATION_ERROR")


class Automation(Document):
    """DocType controller for Automation."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    title: str  # Title
    ref_doctype: str | None = None  # Document type
    trigger: str | None = None  # Trigger
    watch_field: str | None = None  # Field
    from_value: str | None = None  # From value
    to_value: str | None = None  # Changed to
    workflow_actions: str | None = None  # Workflow actions
    date_field: str | None = None  # Date field
    days: int | None = None  # Days
    every_year: bool | None = None  # Every year
    cron: str | None = None  # Cron expression
    next_run: datetime | None = None  # Next run
    condition: str | None = None  # Condition (Python)
    run_as: str | None = None  # Run as
    run_as_user: str | None = None  # User
    stop_on_error: bool | None = None  # Stop on error
    is_enabled: bool | None = None  # Active
    description: str | None = None  # Description
    steps: list[AutomationStep]  # Steps

    # end: auto-generated types

    async def validate(self) -> None:
        await self._validate_trigger()
        condition_error = syntax_error(self.get("condition"))
        if condition_error:
            _invalid(_("Condition: %(error)s") % {"error": condition_error})
        if self.get("run_as") == "User" and not self.get("run_as_user"):
            _invalid(_("Choose the user to run as"))
        await self._validate_steps()

    async def _validate_trigger(self) -> None:
        trigger = self.get("trigger") or "Saved"
        if trigger == SCHEDULE:
            self.ref_doctype = None
            cron = str(self.get("cron") or "").strip()
            if not cron:
                _invalid(_("Write the cron expression"))
            try:
                self.next_run = next_run(cron)
            except ValueError:
                _invalid(_("“%(cron)s” is not a cron expression") % {"cron": cron})
            self.cron = cron
            return
        self.next_run = None
        if not self.get("ref_doctype"):
            _invalid(_("Choose the document type"))
        meta = await doctype_registry.get_meta(str(self.ref_doctype))
        if meta is None:
            _invalid(_("DocType “%(doctype)s” not found") % {"doctype": self.ref_doctype})
        if trigger == "Field changed":
            field = str(self.get("watch_field") or "").strip()
            self.watch_field = field
            if not field or (meta.get_field(field) is None and field not in SYS_FIELDS):
                _invalid(
                    _("“%(field)s” is not a field of %(doctype)s")
                    % {"field": field, "doctype": self.ref_doctype}
                )
        if trigger in DATE_TRIGGERS:
            field = str(self.get("date_field") or "").strip()
            self.date_field = field
            if int(self.get("days") or 0) < 0:
                _invalid(_("Days cannot be negative"))
            fdef = meta.get_field(field) if field else None
            if field not in _SYSTEM_DATES and (fdef is None or not fdef.is_date):
                _invalid(
                    _("“%(field)s” is not a date field of %(doctype)s")
                    % {"field": field, "doctype": self.ref_doctype}
                )

    async def _validate_steps(self) -> None:
        rows = self.get("steps") or []
        if not rows:
            _invalid(_("Add at least one step"))
        scheduled = (self.get("trigger") or "") == SCHEDULE
        doctype = None if scheduled else self.get("ref_doctype")
        for position, row in enumerate(rows, start=1):
            await _validate_step(position, row, doctype, scheduled)


def _row_params(row: Any) -> dict[str, Any]:
    raw = row.get("params") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if not isinstance(raw, dict):
        _invalid(_("Step %(n)s: the parameters are not a JSON object") % {"n": row.get("idx")})
    return raw


async def _validate_step(position: int, row: Any, doctype: str | None, scheduled: bool) -> None:
    def fail(message: str) -> NoReturn:
        _invalid(_("Step %(n)s: %(error)s") % {"n": position, "error": message})

    spec = get_step(str(row.get("step_type") or ""))
    if spec is None:
        fail(_("unknown step “%(step)s”") % {"step": row.get("step_type")})
        return
    if scheduled and spec.needs_doc:
        fail(_("“%(step)s” needs a document - not on a schedule") % {"step": _(spec.label)})
    if not spec.matches(doctype):
        fail(_("“%(step)s” is not for %(doctype)s") % {"step": _(spec.label), "doctype": doctype})
    if error := syntax_error(row.get("condition")):
        fail(_("condition: %(error)s") % {"error": error})
    params = _row_params(row)
    for p in spec.params:
        if p.get("templatable") and (errors := await template_errors(params.get(p["fieldname"]))):
            fail(_("template error - %(error)s") % {"error": errors[0]})
    try:
        await spec.check(params, doctype)
    except StepError as exc:
        fail(str(exc))
