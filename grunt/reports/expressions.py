"""Computed columns of a List report: arithmetic over the report's fields, in SQL.

A column with an ``expression`` instead of a field::

    {"fieldname": "margin", "label": "Margin", "fieldtype": "Float",
     "expression": "round((price - cost) / price * 100, 1)"}

The expression is parsed (Python's own parser, ``mode="eval"``) and every node
is checked against a short list - it is never evaluated as Python. What it may
hold:

* numbers; fields of the report's DocType by fieldname, and through a Link
  (``customer.credit_limit``) - the same fields a field column may read;
* ``+ - * /`` and parentheses; ``/`` is true division, by zero gives empty;
* ``round(x)`` / ``round(x, digits)``, ``abs(x)``, ``coalesce(x, y, ...)`` (the
  first non-empty - ``coalesce(delivered, 0)``), ``days(end, start)`` (days
  from *start* to *end*, fractional for datetimes).

It compiles to one SQL expression, so the column sorts, filters, groups and
aggregates like a stored one.
"""

import ast
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Float, Numeric, cast, func, literal
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.base import ColumnCollection

from grunt.i18n import _

MAX_LENGTH = 500
MAX_NODES = 200

# name -> (fewest, most arguments); None - no upper limit
FUNCTIONS: dict[str, tuple[int, int | None]] = {
    "round": (1, 2),
    "abs": (1, 1),
    "coalesce": (2, None),
    "days": (2, 2),
}

_BINARY = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_UNARY = (ast.UAdd, ast.USub)


class ExpressionError(ValueError):
    """The expression can't be a computed column - the message says why."""


def _field_name(node: ast.expr) -> str | None:
    """``amount`` or ``customer.credit_limit`` (one Link deep), else ``None``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    return None


def _check(node: ast.AST) -> None:
    match node:
        case ast.Expression():
            pass
        case ast.Constant(value=value):
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ExpressionError(
                    _("only numbers may be written in an expression: %(value)s")
                    % {"value": repr(value)}
                )
        case ast.BinOp(op=op):
            if not isinstance(op, _BINARY):
                raise ExpressionError(_("only + - * / are allowed"))
        case ast.UnaryOp(op=op):
            if not isinstance(op, _UNARY):
                raise ExpressionError(_("only + - * / are allowed"))
        case ast.Name() | ast.Attribute():
            name = _field_name(node)  # type: ignore[arg-type]
            if name is None or any(part.startswith("_") for part in name.split(".")):
                raise ExpressionError(_("a field is “fieldname” or “link.fieldname”"))
        case ast.Call(func=ast.Name(id=name), args=args, keywords=[]):
            if name not in FUNCTIONS:
                raise ExpressionError(_("unknown function “%(name)s”") % {"name": name})
            fewest, most = FUNCTIONS[name]
            if len(args) < fewest or (most is not None and len(args) > most):
                raise ExpressionError(_("wrong number of arguments to “%(name)s”") % {"name": name})
            if (
                name == "round"
                and len(args) == 2
                and not (isinstance(args[1], ast.Constant) and type(args[1].value) is int)
            ):
                raise ExpressionError(_("the digits of “round” must be a whole number"))
        case ast.Load() | ast.Add() | ast.Sub() | ast.Mult() | ast.Div() | ast.UAdd() | ast.USub():
            pass  # checked with their BinOp / UnaryOp
        case _:
            raise ExpressionError(
                _("not allowed in an expression: %(what)s")
                % {"what": ast.unparse(node) if isinstance(node, ast.expr) else type(node).__name__}
            )


def parse(expression: str) -> ast.Expression:
    """The checked syntax tree of *expression* (:class:`ExpressionError` if it
    is empty, too long, not valid or holds anything off the list)."""
    source = (expression or "").strip()
    if not source:
        raise ExpressionError(_("the expression is empty"))
    if len(source) > MAX_LENGTH:
        raise ExpressionError(
            _("the expression is longer than %(n)s characters") % {"n": MAX_LENGTH}
        )
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as e:
        raise ExpressionError(_("not a valid expression: %(error)s") % {"error": e.msg}) from None
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise ExpressionError(_("the expression is too long"))
    # A function's name is a Name node too - checked with its call.
    called = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
    for node in nodes:
        if id(node) not in called:
            _check(node)
    return tree


def fields_of(expression: str) -> set[str]:
    """The fieldnames *expression* reads (``customer.credit_limit`` included)."""
    found: set[str] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            for arg in node.args:
                visit(arg)
        elif isinstance(node, ast.Name | ast.Attribute):
            found.add(_field_name(node) or "")  # type: ignore[arg-type]
        else:
            for child in ast.iter_child_nodes(node):
                visit(child)

    visit(parse(expression))
    found.discard("")
    return found


def compile_expression(
    expression: str,
    columns: ColumnCollection[str, Any] | Mapping[str, ColumnElement[Any]],
    days_between: Callable[[Any, Any], Any],
) -> ColumnElement[Any]:
    """*expression* as a SQL expression over *columns* (report fieldname ->
    column); *days_between* is the dialect's ``Dialect.days_between``. A field
    missing from *columns* is an :class:`ExpressionError`."""

    # Attributes of the node, not capture patterns: CodeQL takes a capture in
    # a nested function for a local that may be unbound.
    def build(node: ast.expr) -> Any:
        if isinstance(node, ast.Constant):
            return literal(node.value)
        if isinstance(node, ast.UnaryOp):
            operand = build(node.operand)
            return -operand if isinstance(node.op, ast.USub) else operand
        if isinstance(node, ast.BinOp):
            a, b = build(node.left), build(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            # True division (7 / 2 = 3.5 on every backend); by zero - empty.
            return cast(a, Float) / func.nullif(b, 0)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            # parse() has checked the function and the number of arguments.
            args = node.args
            if node.func.id == "round":
                digits = args[1].value if len(args) == 2 else 0  # type: ignore[attr-defined]
                # PostgreSQL rounds to digits only a numeric, not a double.
                return func.round(cast(build(args[0]), Numeric), digits)
            if node.func.id == "abs":
                return func.abs(build(args[0]))
            if node.func.id == "coalesce":
                return func.coalesce(*(build(a) for a in args))
            if node.func.id == "days":
                return days_between(build(args[0]), build(args[1]))
        name = _field_name(node)
        if name is None or name not in columns:
            raise ExpressionError(_("unknown field “%(name)s”") % {"name": name})
        return columns[name]

    return build(parse(expression).body)
