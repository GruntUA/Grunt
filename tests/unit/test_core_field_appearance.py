"""A core DocType's JSON gives its fields their ``appearance`` on sync."""

from grunt.metadata.doctype import DocType
from grunt.metadata.first_sync import merge_core


def _dt(**field) -> DocType:
    return DocType.model_validate(
        {
            "name": "X",
            "label": "X",
            "module": "core",
            "fields": [{"fieldname": "status", "fieldtype": "Select", **field}],
        }
    )


def test_appearance_comes_from_the_json():
    assert merge_core(_dt(), _dt(appearance="radio")).fields[0].appearance == "radio"


def test_json_replaces_a_stored_appearance():
    merged = merge_core(_dt(appearance="buttons"), _dt(appearance="radio"))
    assert merged.fields[0].appearance == "radio"
