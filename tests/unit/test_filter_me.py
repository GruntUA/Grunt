"""``@me`` in a filter: the signed-in user on user fields (#484)."""

import pytest

from grunt.query.nodes import Cmp, In, Like
from grunt.query.parse import parse_filters


def test_me_on_a_user_field_is_the_user():
    expr = parse_filters({"assigned_to": "@me"}, users={"assigned_to"}, me="u1")

    assert expr == Cmp("assigned_to", "eq", "u1")


def test_me_on_owner_without_meta():
    assert parse_filters({"owner": "@me"}, me="u1") == Cmp("owner", "eq", "u1")


def test_me_in_a_list():
    expr = parse_filters({"owner__in": "@me, u2"}, me="u1")

    assert expr == In("owner", ("u1", "u2"))


def test_me_on_another_field_stays_text():
    expr = parse_filters({"title": "@me"}, users={"assigned_to"}, me="u1")

    assert expr == Cmp("title", "eq", "@me")


def test_me_without_a_user_is_an_error():
    with pytest.raises(ValueError, match="signed-in user"):
        parse_filters({"owner": "@me"})


def test_me_on_a_multilink_to_users():
    from grunt.query.nodes import MultiLink

    expr = parse_filters({"watchers": "@me"}, multilinks={"watchers"}, users={"watchers"}, me="u1")

    assert expr == MultiLink("watchers", ("u1",))


def test_a_comma_without_me_stays_one_string():
    expr = parse_filters({"owner__like": "smith, j"}, me="u1")

    assert expr == Like("owner", "%smith, j%")


def test_filter_expr_takes_the_report_user():
    """A prepared or scheduled report runs as the system for someone: @me is them."""
    from grunt.query.sql import filter_expr

    assert filter_expr({"owner": "@me"}, ["owner"], user="u9") == Cmp("owner", "eq", "u9")
