"""What the automation form's step editor asks the server."""

from typing import Any

from grunt.actions.registry import actions_for_doctype
from grunt.api.context import whitelist
from grunt.automation import trial
from grunt.automation.steps import steps_for
from grunt.i18n import _


@whitelist(method="GET", roles=["System Manager"])
async def step_types(doctype: str | None = None) -> dict[str, Any]:
    """The step types usable on *doctype* (none - a scheduled automation) with
    their parameters, and the document actions a "Run a document action" step
    may run on it."""
    actions = actions_for_doctype(doctype) if doctype else []
    return {
        "steps": [s.to_dict() for s in steps_for(doctype or None)],
        "actions": [{"key": a.key, "label": _(a.label), "fields": a.fields} for a in actions],
    }


@whitelist(method="POST", roles=["System Manager"])
async def trial_run(automation: str, doc_name: str | None = None) -> dict[str, Any]:
    """Try the automation on a document: each step's result, the fields it
    changed and what it would send - then everything is rolled back."""
    return await trial.run(automation, doc_name or None)
