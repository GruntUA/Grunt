"""``@me`` in a filter: the signed-in user on user fields (#484)."""

import pytest

from grunt.query.nodes import Cmp, In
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
