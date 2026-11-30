"""A stored formula sees a field the new document left out as None."""

from typing import Any

import pytest

from grunt.document import formula
from grunt.document.formula import compute_formulas
from grunt.metadata.doctype import DocType

DT: Any = DocType.model_validate(
    {
        "name": "FormulaUnset",
        "label": "Formula unset",
        "module": "Core",
        "fields": [
            {"fieldname": "due_date", "label": "Due", "fieldtype": "Date"},
            {"fieldname": "status", "label": "Status", "fieldtype": "Data"},
            {
                "fieldname": "is_overdue",
                "label": "Overdue",
                "fieldtype": "Check",
                "formula": "bool(due_date) and status != 'Closed'",
            },
        ],
    }
)


@pytest.mark.asyncio
async def test_left_out_field_reads_as_none(monkeypatch):
    warnings: list[str] = []
    monkeypatch.setattr(formula.log, "warning", lambda event, **_kw: warnings.append(event))
    row = await compute_formulas(DT, {"status": "Open"})
    assert not row["is_overdue"]
    assert warnings == []


@pytest.mark.asyncio
async def test_given_field_is_used():
    row = await compute_formulas(DT, {"status": "Open", "due_date": "2026-01-01"})
    assert row["is_overdue"]


def test_read_formula_inputs():
    """What a row of chosen columns must also fetch: stored fields and MultiLink
    ones the formula reads - not names that are no field (``today``, ``len``)."""
    from grunt.document.formula import read_formula_inputs

    dt: Any = DocType.model_validate(
        {
            "name": "FormulaInputs",
            "label": "Formula inputs",
            "module": "Core",
            "fields": [
                {"fieldname": "due_date", "label": "Due", "fieldtype": "Date"},
                {
                    "fieldname": "members",
                    "label": "Members",
                    "fieldtype": "MultiLink",
                    "options": "User",
                },
                {
                    "fieldname": "late",
                    "label": "Late",
                    "fieldtype": "Check",
                    "is_virtual": True,
                    "read_formula": "bool(due_date) and str(due_date) < str(today)",
                },
                {
                    "fieldname": "size",
                    "label": "Size",
                    "fieldtype": "Int",
                    "is_virtual": True,
                    "read_formula": "len(members or []) + (1 if owner else 0)",
                },
            ],
        }
    )
    assert read_formula_inputs(dt, ["late"]) == {"due_date"}
    assert read_formula_inputs(dt, ["size"]) == {"members", "owner"}
    assert read_formula_inputs(dt, ["due_date"]) == set()


def _chained() -> Any:
    return DocType.model_validate(
        {
            "name": "FormulaChain",
            "label": "Formula chain",
            "module": "Core",
            "fields": [
                {"fieldname": "qty", "label": "Qty", "fieldtype": "Int"},
                {
                    "fieldname": "double",
                    "label": "Double",
                    "fieldtype": "Int",
                    "is_virtual": True,
                    "read_formula": "qty * 2",
                },
                {
                    "fieldname": "quad",
                    "label": "Quad",
                    "fieldtype": "Int",
                    "is_virtual": True,
                    "read_formula": "double * 2",
                },
            ],
        }
    )


def test_read_formula_inputs_through_virtual_fields():
    from grunt.document.formula import read_formula_closure, read_formula_inputs

    dt = _chained()
    assert read_formula_closure(dt, ["quad"]) == {"quad", "double"}
    assert read_formula_inputs(dt, ["quad"]) == {"qty"}


@pytest.mark.asyncio
async def test_only_a_virtual_field_that_reads_another():
    from grunt.document.formula import evaluate_read_formulas

    row = await evaluate_read_formulas(_chained(), {"qty": 3}, only=["quad"])
    assert row["quad"] == 12


@pytest.mark.asyncio
async def test_a_virtual_field_declared_before_the_one_it_reads():
    from grunt.document.formula import evaluate_read_formulas

    dt = _chained()
    dt.fields = [dt.fields[0], dt.fields[2], dt.fields[1]]  # quad before double
    assert (await evaluate_read_formulas(dt, {"qty": 3}, only=["quad"]))["quad"] == 12
    assert (await evaluate_read_formulas(dt, {"qty": 3}))["quad"] == 12


def _formulas(*fields: tuple[str, str]) -> Any:
    return DocType.model_validate(
        {
            "name": "FormulaOrder",
            "label": "Formula order",
            "module": "Core",
            "fields": [
                {"fieldname": "qty", "label": "Qty", "fieldtype": "Int"},
                *(
                    {"fieldname": n, "label": n, "fieldtype": "Int", "formula": f}
                    for n, f in fields
                ),
            ],
        }
    )


@pytest.mark.asyncio
async def test_formulas_that_read_each_other_keep_field_order():
    dt = _formulas(("a", "b + 1"), ("b", "a + 1"))
    row = await compute_formulas(dt, {"qty": 0, "a": 1, "b": 10})
    assert (row["a"], row["b"]) == (11, 12)


@pytest.mark.asyncio
async def test_a_comprehension_variable_is_no_dependency():
    dt = _formulas(("total", "sum(amount for amount in [qty, qty])"), ("amount", "total // 2"))
    row = await compute_formulas(dt, {"qty": 3})
    assert (row["total"], row["amount"]) == (6, 3)


def test_names_read_through_scopes():
    from grunt.document.formula import _names_read

    assert _names_read("amount + sum(amount for amount in [qty])") == {"amount", "sum", "qty"}
    assert _names_read("[x for x in items if x > limit]") == {"items", "limit"}
    assert _names_read("(lambda v, w=base: v + w + extra)(1)") == {"base", "extra"}
    assert _names_read("(n := qty) * n") == {"qty", "n"}
