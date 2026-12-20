"""Unit tests for operator-aware filters: ``grunt.query.sql.filter_expr`` compiled
by ``grunt.query.compile_sql.to_sql``.

These exercise filters against a real SQLAlchemy table so the
compiled SQL is checked directly — in particular that the list-level parser
supports the same operators as the ``grunt.db`` count path (regression: the
``nin`` operator was silently dropped, so ``get_list`` and ``count`` disagreed).

Every read path (``grunt.db``, document lists, trees, reports) goes through
``filter_expr``, and virtual DocTypes evaluate the same expression in memory -
one implementation, not several that could drift apart again.
"""

import pytest
from sqlalchemy import Column, Date, Integer, MetaData, String, Table, select

from grunt.query.compile_sql import to_sql
from grunt.query.evaluate import matches
from grunt.query.nodes import TRUE
from grunt.query.parse import FILTER_OPS, is_truthy, parse_filters, split_key
from grunt.query.sql import filter_expr

_META = MetaData()
_TABLE = Table(
    "t",
    _META,
    Column("doctype", String),
    Column("status", String),
    Column("due_date", String),
    Column("foo__bar", String),
    Column("qty", Integer),
    Column("signed_on", Date),
)


def filter_rows(rows: list[dict], filters: dict) -> list[dict]:
    """*rows* matching *filters* in memory - as a virtual DocType's store does."""
    expr = parse_filters(filters)
    return [r for r in rows if matches(expr, r)]


def _sql(filters: dict) -> str:
    expr = filter_expr(filters, _TABLE.c.keys())
    stmt = select(_TABLE.c.doctype)
    if expr != TRUE:
        stmt = stmt.where(to_sql(expr, _TABLE))
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


class TestApplyFilters:
    def test_eq(self):
        assert "t.doctype = 'Invoice'" in _sql({"doctype": "Invoice"})

    def test_explicit_eq_suffix(self):
        # `field__eq` must resolve to the column, not be treated as a column
        # literally named "field__eq" (which would silently drop the filter).
        assert "t.status = 'Active'" in _sql({"status__eq": "Active"})

    def test_in_list(self):
        sql = _sql({"doctype__in": ["A", "B"]})
        assert "IN ('A', 'B')" in sql and "NOT IN" not in sql

    def test_in_csv(self):
        assert "IN ('A', 'B')" in _sql({"doctype__in": "A,B"})

    def test_in_csv_trims_spaces_and_blanks(self):
        assert "IN ('A', 'B')" in _sql({"doctype__in": " A, B,"})

    def test_nin_list(self):
        sql = _sql({"doctype__nin": ["UserSession", "AppMenu"]})
        assert "NOT IN ('UserSession', 'AppMenu')" in sql

    def test_nin_csv(self):
        assert "NOT IN ('A', 'B')" in _sql({"doctype__nin": "A,B"})

    def test_ne(self):
        assert "t.doctype != 'X'" in _sql({"doctype__ne": "X"})

    def test_ne_and_neq_alias(self):
        assert "t.doctype != 'X'" in _sql({"doctype__neq": "X"})

    def test_ilike(self):
        assert "lower(t.status) LIKE lower('%x%')" in _sql({"status__ilike": "x"})

    def test_lte_or_null(self):
        sql = _sql({"due_date__lte_or_null": "2026-01-01"})
        assert "t.due_date <= '2026-01-01'" in sql and "t.due_date IS NULL" in sql

    def test_isnull_true_bool_and_string(self):
        assert "t.due_date IS NULL" in _sql({"due_date__isnull": True})
        assert "t.due_date IS NULL" in _sql({"due_date__isnull": "true"})

    def test_isnull_false_bool_and_string(self):
        assert "t.due_date IS NOT NULL" in _sql({"due_date__isnull": False})
        assert "t.due_date IS NOT NULL" in _sql({"due_date__isnull": "false"})

    def test_nlike_keeps_nulls(self):
        sql = _sql({"status__nlike": "x"})
        assert "t.status IS NULL" in sql and "lower(t.status) NOT LIKE lower('%x%')" in sql

    def test_is_not_set_text_covers_null_and_empty(self):
        sql = _sql({"status__is": "not set"})
        assert "t.status IS NULL OR t.status = ''" in sql

    def test_is_set_text_negates_empty(self):
        sql = _sql({"status__is": "set"})
        assert "NOT (t.status IS NULL OR t.status = '')" in sql

    def test_is_not_set_non_text_is_null_only(self):
        sql = _sql({"qty__is": "not set"})
        assert "t.qty IS NULL" in sql and "''" not in sql

    def test_year_on_date_column_is_a_range(self):
        # A range, not strftime/EXTRACT — keeps an index on the column usable.
        sql = _sql({"signed_on__year": "2022"})
        assert "t.signed_on >= '2022-01-01'" in sql and "t.signed_on < '2023-01-01'" in sql

    def test_year_on_text_column_compares_iso_strings(self):
        sql = _sql({"due_date__year": 2022})
        assert "t.due_date >= '2022-01-01'" in sql and "t.due_date < '2023-01-01'" in sql

    def test_year_not_a_number_matches_nothing(self):
        assert "WHERE false" in _sql({"signed_on__year": "abc"})

    def test_field_with_double_underscore_not_misparsed(self):
        # A real column named foo__bar (no operator) must compare equal, not be
        # split into foo + op "bar".
        assert "t.foo__bar = 'v'" in _sql({"foo__bar": "v"})

    def test_unknown_column_is_rejected(self):
        # Dropping it would widen the result - a typo must not mean "no filter".
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            _sql({"missing__nin": ["a"]})
        assert exc.value.status_code == 422
        assert "missing" in str(exc.value.detail)


class TestInMemoryInFilter:
    """In-memory filtering parses in / nin operands like SQL does."""

    ROWS = [{"s": "A"}, {"s": "B"}, {"s": "C"}]

    def _apply(self, filters):
        return [r["s"] for r in filter_rows(self.ROWS, filters)]

    def test_in_list_and_csv(self):
        assert self._apply({"s__in": ["A", "B"]}) == ["A", "B"]
        assert self._apply({"s__in": "A, B"}) == ["A", "B"]

    def test_nin_list(self):
        assert self._apply({"s__nin": ["A"]}) == ["B", "C"]


class TestInMemoryYearFilter:
    ROWS = [{"d": "2021-12-31"}, {"d": "2022-01-01"}, {"d": "2022-12-31 23:59"}, {"d": None}]

    def _apply(self, filters):
        return [r["d"] for r in filter_rows(self.ROWS, filters)]

    def test_year(self):
        assert self._apply({"d__year": "2022"}) == ["2022-01-01", "2022-12-31 23:59"]

    def test_year_not_a_number_matches_nothing(self):
        assert self._apply({"d__year": "abc"}) == []


class TestSplitKey:
    def test_known_suffixes(self):
        assert split_key("status") == ("status", "eq")
        assert split_key("due__lte_or_null") == ("due", "lte_or_null")
        assert split_key("name__ilike") == ("name", "ilike")
        assert split_key("x__isnull") == ("x", "isnull")

    def test_unknown_suffix_stays_in_the_field(self):
        assert split_key("foo__bar") == ("foo__bar", "eq")
        assert split_key("dept__child_of") == ("dept__child_of", "eq")


@pytest.mark.parametrize("op", FILTER_OPS)
def test_every_operator_is_handled_by_sql_and_virtual(op):
    """FILTER_OPS is the one list both backends are driven by — each operator
    must yield a SQL clause *and* be implemented for in-memory rows."""
    value = "set" if op == "is" else "1"
    assert filter_expr({f"qty__{op}": value}, _TABLE.c.keys()) != TRUE
    filter_rows([{"qty": 1}], {f"qty__{op}": value})


def test_virtual_rejects_unknown_operator():
    with pytest.raises(ValueError, match="child_of"):
        filter_rows([{"dept": "A"}], {"dept__child_of": "A"})


@pytest.mark.parametrize("value", ["yes", "true", "1", True, "no", "false", "0", False])
def test_virtual_isnull_reads_value_like_sql(value):
    rows = [{"qty": None}, {"qty": 1}]
    expected = [rows[0]] if is_truthy(value) else [rows[1]]
    assert filter_rows(rows, {"qty__isnull": value}) == expected
