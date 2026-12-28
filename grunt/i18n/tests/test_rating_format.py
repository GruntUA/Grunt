"""Rating as text: the row of stars follows the field's ``max_value``."""

import pytest

from grunt.i18n.values import ValueFormatter
from grunt.metadata.field import DocField


@pytest.mark.parametrize(
    ("n", "out_of", "text"),
    [
        (2, 3, "★★☆ 2"),
        (7, 10, "★★★★★★★☆☆☆ 7"),
        (40, 100, "40"),
        (3.5, 5, "★★★½☆ 3.5"),
        (17, 5, "17"),
    ],
)
def test_rating_scale(n, out_of, text):
    assert ValueFormatter.rating(n, out_of) == text


@pytest.mark.parametrize(("max_value", "text"), [(3, "★★☆ 2"), (None, "★★☆☆☆ 2")])
def test_scale_comes_from_the_field(max_value, text):
    field = DocField(fieldname="score", fieldtype="Rating", max_value=max_value)
    assert ValueFormatter("DD.MM.YYYY", None, "uk")(2, field) == text
