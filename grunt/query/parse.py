"""Filter dicts -> :mod:`grunt.query.nodes`.

``{"status": "Open", "amount__gte": 10, "title__is": "set"}`` - a key is a
field name plus an optional ``__<op>`` suffix (see ``FILTER_OPS``); all
conditions are ANDed. A bare string filter means ``name == <string>``.

Two keys hold a group instead - a list of such dicts, any of which (``$or``) or
all of which (``$and``) must match::

    {"owner": "@me", "$or": [{"priority": "High"}, {"due__lt": "today"}]}

``$and`` is also how one key is used twice. In a query string the list is JSON.

Given *multilinks* (the DocType's MultiLink fields - no column of their own),
``tags=a`` / ``tags__in`` match documents linking any of the values, ``__ne`` /
``__nin`` those linking none of them, ``__is`` / ``__isnull`` - having any link.

``@me`` on a user field (*users*: Link fields to ``User``; ``owner`` and
``modified_by`` always) is the signed-in user (*me*), alone or in an ``__in``
list - one filter for "assigned to me" / "created by me" for everyone.

Given *dates* (field -> ``"date"`` / ``"datetime"``), a relative day
(``today``, ``today-30`` - :mod:`grunt.utils.dates`) on such a field is resolved
here, so SQL and rows in memory get the same values: on a date - that day; on a
date-and-time - the whole local day (``= today`` any moment of today, ``<= today``
up to its end, ``__in`` - within one of the days).
"""

import json
from collections.abc import Collection, Iterator, Mapping
from datetime import date, timedelta
from typing import Any

from grunt.query.nodes import (
    FALSE,
    Cmp,
    Empty,
    Expr,
    In,
    Like,
    MultiLink,
    Null,
    Year,
    and_,
    or_,
)
from grunt.utils.dates import local_day_start, relative_date

#: The filter value meaning the signed-in user.
ME = "@me"
#: Columns of every DocType that hold a user.
USER_COLUMNS = frozenset({"owner", "modified_by"})

# Operators a filter key may end with (``field__<op>``; no suffix = ``eq``).
# Ordered longest-first so multi-word suffixes (``__lte_or_null``) win over
# their prefixes.
FILTER_OPS = (
    "lte_or_null",
    "isnull",
    "nlike",
    "like",
    "ilike",
    "gte",
    "lte",
    "nin",
    "neq",
    "year",
    "gt",
    "lt",
    "eq",
    "in",
    "ne",
    "is",
)


# Filter-bar ("display") operator -> ``FILTER_OPS`` suffix. The vocabulary of
# report conditions and saved list filters; the frontend twin is FILTER_OPS in
# frontend/src/core/filterOps.ts (tests/unit/test_filter_ops_sync.py).
# ``child_of`` is not a ``parse_filters`` operator: callers expand it to the
# subtree first (grunt.document.query.expand_child_of_filters).
DISPLAY_OPS: dict[str, str] = {
    "=": "eq",
    "!=": "ne",
    ">": "gt",
    "<": "lt",
    ">=": "gte",
    "<=": "lte",
    "like": "ilike",
    "not like": "nlike",
    "in": "in",
    "not in": "nin",
    "is set": "is",
    "is not set": "is",
    "child_of": "child_of",
}


def split_key(key: str) -> tuple[str, str]:
    """``"amount__gte"`` -> ``("amount", "gte")``; no known suffix -> ``(key, "eq")``.

    Only known operators are split off, so a field literally named ``foo__bar``
    stays whole instead of being misread as ``foo`` + op ``bar``.
    """
    for op in FILTER_OPS:
        if key.endswith(f"__{op}"):
            return key[: -len(op) - 2], op
    return key, "eq"


#: Filter keys that hold a group: a list of filter dicts.
GROUP_KEYS = ("$and", "$or")
#: How deep groups may be nested - far past what a person builds.
_MAX_DEPTH = 5


def group_items(key: str, value: Any) -> list[dict[str, Any]]:
    """The filter dicts of the group *key* - from a list, or its JSON (a query
    string). An empty group or an empty dict in it raises ``ValueError``: it says
    nothing about which rows are meant."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError, RecursionError:
            value = None
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, dict) and item for item in value)
    ):
        raise ValueError(f"The filter group {key!r} must be a list of filters")
    return value


def _enter_group(depth: int) -> int:
    if depth == _MAX_DEPTH:
        raise ValueError(f"Filter groups are nested deeper than {_MAX_DEPTH} levels")
    return depth + 1


def filter_keys(filters: Mapping[str, Any], depth: int = 0) -> Iterator[str]:
    """The condition keys of *filters*, those inside groups included."""
    for key, value in filters.items():
        if key in GROUP_KEYS:
            inner = _enter_group(depth)
            for item in group_items(key, value):
                yield from filter_keys(item, inner)
        else:
            yield key


def is_truthy(value: Any) -> bool:
    """Interpret filter values that may arrive as bools or query strings."""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "0", "no")
    return bool(value)


def as_list(value: Any) -> list[Any]:
    """Normalise an ``in``/``nin`` operand from either a list or a CSV string
    (``"a, b,"`` -> ``["a", "b"]``)."""
    if isinstance(value, (list, tuple)):
        return list(value)
    return [v.strip() for v in str(value).split(",") if v.strip()]


def _not_set(value: Any) -> bool:
    return str(value).strip().lower() == "not set"


def _year(field: str, value: Any) -> Expr:
    """A value that is not a year matches nothing instead of dropping the filter."""
    try:
        year = int(str(value).strip())
    except ValueError:
        return FALSE
    return Year(field, year) if 1 <= year < 9999 else FALSE


def _leaf(field: str, op: str, value: Any) -> Expr:
    match op:
        case "eq" | "ne" | "gt" | "gte" | "lt" | "lte":
            return Cmp(field, op, value)
        case "neq":
            return Cmp(field, "ne", value)
        case "lte_or_null":
            return or_(Cmp(field, "lte", value), Null(field))
        # like ignores case like ilike - as SQLite always did
        case "like" | "ilike":
            return Like(field, f"%{value}%")
        case "nlike":
            return Like(field, f"%{value}%", negate=True)
        case "in" | "nin":
            return In(field, tuple(as_list(value)), negate=op == "nin")
        case "isnull":
            return Null(field, negate=not is_truthy(value))
        case "is":
            return Empty(field, negate=not _not_set(value))
        case "year":
            return _year(field, value)
    raise NotImplementedError(f"Filter operator {op!r} not supported")


def _day_bounds(day: date) -> tuple[Any, Any]:
    return local_day_start(day), local_day_start(day + timedelta(days=1))


def _within(field: str, day: date) -> Expr:
    lo, hi = _day_bounds(day)
    return and_(Cmp(field, "gte", lo), Cmp(field, "lt", hi))


def _outside(field: str, day: date) -> Expr:
    """NULL is outside nothing - as SQL ``NOT IN`` / ``!=``."""
    lo, hi = _day_bounds(day)
    return or_(Cmp(field, "lt", lo), Cmp(field, "gte", hi))


def _relative_day(field: str, op: str, value: Any, kind: str) -> Expr | None:
    """A relative day on a date (*kind* ``"date"``) or date-and-time field;
    ``None`` - not a relative value (or an operator it means nothing to)."""
    if op in ("in", "nin"):
        values = as_list(value)
        days = [relative_date(v) for v in values]
        if not any(days):
            return None
        if kind == "date":
            resolved = tuple(d or v for d, v in zip(days, values, strict=True))
            return In(field, resolved, negate=op == "nin")
        fixed = tuple(v for d, v in zip(days, values, strict=True) if d is None)
        relative = [d for d in days if d is not None]
        if op == "in":
            exact = [In(field, fixed)] if fixed else []
            return or_(*(_within(field, d) for d in relative), *exact)
        exact = [In(field, fixed, negate=True)] if fixed else []
        return and_(*(_outside(field, d) for d in relative), *exact)
    day = relative_date(value)
    if day is None or op not in ("eq", "ne", "neq", "gt", "gte", "lt", "lte", "lte_or_null"):
        return None
    if kind == "date":
        return _leaf(field, op, day)
    lo, hi = _day_bounds(day)
    match op:
        case "eq":
            return _within(field, day)
        case "ne" | "neq":
            return _outside(field, day)
        case "gt":
            return Cmp(field, "gte", hi)
        case "gte":
            return Cmp(field, "gte", lo)
        case "lt":
            return Cmp(field, "lt", lo)
        case "lte":
            return Cmp(field, "lt", hi)
    return or_(Cmp(field, "lt", hi), Null(field))  # lte_or_null


def _multilink(field: str, op: str, value: Any) -> Expr | None:
    """``None`` - an operator a MultiLink field doesn't support."""
    match op:
        case "eq" | "in":
            values = as_list(value) if op == "in" else [value]
            return MultiLink(field, tuple(str(v) for v in values))
        case "ne" | "neq" | "nin":
            values = as_list(value) if op == "nin" else [value]
            return MultiLink(field, tuple(str(v) for v in values), negate=True)
        case "isnull":
            return MultiLink(field, None, negate=is_truthy(value))
        case "is":
            return MultiLink(field, None, negate=_not_set(value))
    return None


def _resolve_me(value: Any, me: str | None) -> Any:
    """*value* with ``@me`` replaced by *me* (a CSV / list operand too)."""
    if isinstance(value, str) and "," in value:
        parts = as_list(value)
        if ME not in parts:
            return value  # a plain string with a comma ("smith, j" for like)
        value = parts
    if isinstance(value, (list, tuple)):
        if ME not in value:
            return value
        return [_resolve_me(v, me) for v in value]
    if value != ME:
        return value
    if me is None:
        raise ValueError(f"{ME!r} in a filter needs a signed-in user")
    return me


def parse_filters(
    filters: str | dict[str, Any] | None,
    *,
    fields: Collection[str] | None = None,
    multilinks: Collection[str] = (),
    dates: Mapping[str, str] | None = None,
    users: Collection[str] = USER_COLUMNS,
    me: str | None = None,
    depth: int = 0,
) -> Expr:
    """The filters as one expression (``TRUE`` for none).

    *fields* - the fields that exist (a SQL table: its columns); a filter on
    any other raises ``ValueError``, as an operator a MultiLink field doesn't
    support does - dropping it would quietly return rows the caller filtered
    out (a typo, a renamed field, a virtual one). ``None`` - every field exists
    (rows in memory), and a key with an operator nobody knows
    (``dept__child_of``) raises. *depth* - how many groups these filters are in.
    """
    if isinstance(filters, str):
        return Cmp("name", "eq", filters)
    items: list[Expr] = []
    for key, value in (filters or {}).items():
        if key in GROUP_KEYS:
            inner = _enter_group(depth)
            group = [
                parse_filters(
                    item,
                    fields=fields,
                    multilinks=multilinks,
                    dates=dates,
                    users=users,
                    me=me,
                    depth=inner,
                )
                for item in group_items(key, value)
            ]
            items.append(or_(*group) if key == "$or" else and_(*group))
            continue
        field, op = split_key(key)
        if field in users:
            value = _resolve_me(value, me)
        if field in multilinks:
            if (node := _multilink(field, op, value)) is None:
                raise ValueError(f"Unsupported filter operator for a MultiLink field in {key!r}")
            items.append(node)
            continue
        if fields is None:
            if "__" in field:
                raise ValueError(f"Unsupported filter operator in {key!r}")
        elif field not in fields:
            raise ValueError(f"Unknown filter field: {field!r}")
        node = _relative_day(field, op, value, dates[field]) if dates and field in dates else None
        if node is not None:
            items.append(node)
            continue
        items.append(_leaf(field, op, value))
    return and_(*items)
