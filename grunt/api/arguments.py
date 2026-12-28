"""Type check of the arguments a request passes to a whitelisted method.

Only parameters annotated with plain scalars (``str``, ``int``, ``float``,
``bool``, their unions, ``None``) are checked: a dict sent as an email used to
reach the database driver and come back as a 500. Anything richer is the
method's own business.
"""

import functools
import inspect
import types
import typing
from typing import Any

from pydantic import ConfigDict, TypeAdapter, ValidationError

from grunt.errors import unprocessable
from grunt.i18n import _

_SCALARS = frozenset({str, int, float, bool})
# A record's number typed into a text parameter is common and harmless.
_CONFIG = ConfigDict(coerce_numbers_to_str=True)


def _scalar_types(annotation: Any) -> set[Any]:
    """The scalars *annotation* is made of; empty if there is anything else in it."""
    union = typing.get_origin(annotation) in (typing.Union, types.UnionType)
    members = set(typing.get_args(annotation)) if union else {annotation}
    members.discard(type(None))
    return members if members <= _SCALARS else set()


@functools.lru_cache(maxsize=4096)
def _scalar_params(method: Any) -> dict[str, tuple[TypeAdapter[Any], bool]]:
    """``{parameter: (validator, takes text)}`` of the scalar parameters."""
    try:
        hints = typing.get_type_hints(inspect.unwrap(method))
    except Exception:  # an annotation that does not resolve - nothing to check by
        return {}
    hints.pop("return", None)
    return {
        name: (TypeAdapter(hint, config=_CONFIG), str in scalars)
        for name, hint in hints.items()
        if (scalars := _scalar_types(hint))
    }


def check_arguments(method: Any, args: dict[str, Any]) -> dict[str, Any]:
    """*args* with the scalar ones read as their declared types; 422 for a
    value that cannot be.

    ``None``, and ``""`` for a number or a flag, are how clients send an empty
    field: they pass as they are.
    """
    checked = dict(args)
    wrong: list[str] = []
    for name, (adapter, takes_text) in _scalar_params(method).items():
        value = args.get(name)
        if value is None or (value == "" and not takes_text):
            continue
        try:
            checked[name] = adapter.validate_python(value)
        except ValidationError:
            wrong.append(name)
    if wrong:
        raise unprocessable(
            _("Wrong type of parameters: %(items)s") % {"items": ", ".join(sorted(wrong))}
        )
    return checked
