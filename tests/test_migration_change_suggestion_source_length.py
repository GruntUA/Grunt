"""Migration 0034: the stored ``ChangeSuggestion.source`` gets ``max_length`` 140."""

import importlib
import json
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration: Any = importlib.import_module(
    "grunt.db.migrations.versions.0034_change_suggestion_source_length"
)


def _source_after(stored: dict[str, Any]) -> dict[str, Any]:
    engine = sa.create_engine("sqlite://")
    other = {"fields": [{"fieldname": "source", "fieldtype": "Data"}]}
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE grunt_metadata_doc_type (name TEXT, definition JSON)"))
        for name, definition in (("ChangeSuggestion", stored), ("Other", other)):
            conn.execute(
                sa.text("INSERT INTO grunt_metadata_doc_type VALUES (:n, :d)"),
                {"n": name, "d": json.dumps(definition)},
            )
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        rows = dict(
            conn.execute(sa.text("SELECT name, definition FROM grunt_metadata_doc_type")).all()
        )
    assert json.loads(rows["Other"]) == other  # another DocType's field of that name stays
    return next(
        f for f in json.loads(rows["ChangeSuggestion"])["fields"] if f["fieldname"] == "source"
    )


def _definition(**source: Any) -> dict[str, Any]:
    return {
        "fields": [
            {"fieldname": "ref_doctype", "fieldtype": "Link"},
            {"fieldname": "source", "fieldtype": "Data", **source},
        ]
    }


def test_the_default_length_becomes_140():
    assert _source_after(_definition())["max_length"] == 140


@pytest.mark.parametrize("length", [64, 200])
def test_a_length_the_site_set_stays(length):
    assert _source_after(_definition(max_length=length))["max_length"] == length


def test_no_table_is_fine():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
