"""``$and`` / ``$or`` groups in a filter dict (:func:`grunt.query.parse.parse_filters`)."""

import pytest

from grunt.query.nodes import And, Cmp, Or
from grunt.query.parse import filter_keys, parse_filters


def _nested(levels: int) -> dict:
    filters: dict = {"a": 1}
    for _level in range(levels):
        filters = {"$or": [filters, {"b": 2}]}
    return filters


def test_a_group_is_anded_with_the_other_conditions():
    a, b, c = (Cmp(f, "eq", 1) for f in "abc")
    assert parse_filters({"a": 1, "$or": [{"b": 1}, {"c": 1}]}) == And((a, Or((b, c))))


@pytest.mark.parametrize(
    "value", [[], {}, {"a": 1}, "", "[", '{"a": 1}', None, ["a"], [{}], [{"a": 1}, {}], [None]]
)
@pytest.mark.parametrize("key", ["$and", "$or"])
def test_a_malformed_group_is_refused(key, value):
    with pytest.raises(ValueError, match="group"):
        parse_filters({key: value})


def test_nesting_is_limited():
    parse_filters(_nested(5))
    with pytest.raises(ValueError, match="nested"):
        parse_filters(_nested(6))


def test_an_unknown_field_in_a_group_is_refused():
    with pytest.raises(ValueError, match="nope"):
        parse_filters({"$or": [{"a": 1}, {"nope": 1}]}, fields={"a"})


def test_filter_keys_looks_into_groups():
    filters = {"a__gt": 1, "$or": [{"b": 1}, {"$and": '[{"c__in": "x"}]'}]}
    assert list(filter_keys(filters)) == ["a__gt", "b", "c__in"]
