"""A core DocType's JSON gives its fields their ``on_delete`` on sync."""

from grunt.metadata.doctype import DocType
from grunt.metadata.first_sync import merge_core


def _dt(**field) -> DocType:
    return DocType.model_validate(
        {
            "name": "X",
            "label": "X",
            "module": "core",
            "fields": [{"fieldname": "ref", "fieldtype": "Link", "options": "Y", **field}],
        }
    )


def test_on_delete_comes_from_the_json():
    assert merge_core(_dt(), _dt(on_delete="restrict")).fields[0].on_delete == "restrict"


def test_json_replaces_a_stored_on_delete():
    merged = merge_core(_dt(on_delete="cascade"), _dt(on_delete="restrict"))
    assert merged.fields[0].on_delete == "restrict"
