"""Conditions and templates of an automation.

A condition is a Python expression (``simpleeval``, as in notification rules)
on ``doc``, ``before``, ``user``, ``steps`` and ``trigger``; ``doc.status``
reads like ``doc["status"]`` and a missing field is ``None``. A template is
Jinja in the notification rules' sandbox, on the same names.
"""

import ast
from typing import Any

from jinja2 import TemplateError

from grunt.i18n import _
lazy from grunt.notification.rules import check_template, render_strict


class ExpressionError(Exception):
    """A condition or a template failed - the message says which and why."""


class _Fields(dict):
    """``doc.field`` as well as ``doc['field']``; a missing field is ``None``."""

    def __getattr__(self, key: str) -> Any:
        return self.get(key)


def _names(context: dict[str, Any]) -> dict[str, Any]:
    names = dict(context)
    for key in ("doc", "before"):
        names[key] = _Fields(names.get(key) or {})
    return names


def syntax_error(condition: str | None) -> str | None:
    """Why *condition* is not an expression, or None."""
    if not condition or not condition.strip():
        return None
    try:
        ast.parse(condition.strip(), mode="eval")
    except SyntaxError as exc:
        return exc.msg
    return None


def evaluate(condition: str | None, context: dict[str, Any]) -> bool:
    """*condition* on *context* (empty - true); :class:`ExpressionError` if it fails."""
    if not condition or not condition.strip():
        return True
    from simpleeval import simple_eval

    try:
        return bool(simple_eval(condition.strip(), names=_names(context)))
    except Exception as exc:  # noqa: BLE001 - anything a user-written expression raises
        raise ExpressionError(
            _("Condition “%(condition)s” failed: %(error)s")
            % {"condition": condition.strip(), "error": exc}
        ) from exc


async def render(value: Any, context: dict[str, Any]) -> Any:
    """*value* with Jinja rendered - a string, or the strings in a dict / list."""
    if isinstance(value, str):
        try:
            return await render_strict(value, _names(context))
        except (TemplateError, ValueError, TypeError, AttributeError) as exc:
            raise ExpressionError(
                _("Template “%(template)s” failed: %(error)s")
                % {"template": value[:200], "error": exc}
            ) from exc
    if isinstance(value, dict):
        return {k: await render(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [await render(v, context) for v in value]
    return value


async def template_errors(value: Any) -> list[str]:
    """Syntax errors of the templates in *value* (a string, dict or list)."""
    if isinstance(value, str):
        error = await check_template(value)
        return [error] if error else []
    if isinstance(value, dict):
        return [e for v in value.values() for e in await template_errors(v)]
    if isinstance(value, list):
        return [e for v in value for e in await template_errors(v)]
    return []


def condition_holds(
    rule: dict[str, Any],
    doc: dict[str, Any] | None,
    before: dict[str, Any] | None = None,
    user: str = "",
) -> tuple[bool, str | None]:
    """Whether the rule's condition lets a run be queued, and why it broke.

    A broken condition queues the run anyway, with the error - it is logged as
    Failed, with why, instead of silently never running."""
    try:
        passed = evaluate(
            rule.get("condition"),
            {"doc": doc or {}, "before": before or {}, "user": user, "trigger": rule["trigger"]},
        )
    except ExpressionError as exc:
        return True, str(exc)
    return bool(passed), None
