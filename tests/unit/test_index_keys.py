"""Index declarations checked against the backend's key limits before a save.

On MySQL an index key takes no long text or JSON and at most 3072 bytes; a
DocType asking for more is refused with a 422 naming its fields, not left to
fail at schema sync with a bare database error. SQLite and PostgreSQL index
whatever Grunt makes.
"""

import pytest
from fastapi import HTTPException
from sqlalchemy import Column, Double, Numeric, String, Time

from grunt.db.dialects.mysql import MysqlDialect
from grunt.db.dialects.postgresql import PostgresDialect
from grunt.db.dialects.sqlite import SqliteDialect
from grunt.db.types import CheckBool, IsoDate, UtcDateTime
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import DocTypeRegistry
from grunt.startup.doctypes import bundled_core_doctypes

_FIELDS = [
    {"fieldname": "code", "label": "Code", "fieldtype": "Data"},
    {"fieldname": "long_code", "label": "Long Code", "fieldtype": "Data", "max_length": 1000},
    {"fieldname": "notes", "label": "Notes", "fieldtype": "LongText"},
    {"fieldname": "payload", "label": "Payload", "fieldtype": "JSON"},
    {"fieldname": "qty", "label": "Qty", "fieldtype": "Int"},
]


def _doctype(**extra) -> DocType:
    fields = [dict(f) for f in _FIELDS]
    for f in fields:
        f.update(extra.pop(f["fieldname"], {}))
    return DocType.model_validate(
        {"name": "IkThing", "label": "Ik Thing", "module": "core", "fields": fields, **extra}
    )


_REFUSED_ON_MYSQL = {
    "unique long text": ({"notes": {"unique": True}}, "notes"),
    "indexed JSON": ({"payload": {"index": True}}, "payload"),
    "composite index with long text": ({"indexes": [["code", "notes"]]}, "notes"),
    "unique VARCHAR(1000)": ({"long_code": {"unique": True}}, "4000"),
    "indexed VARCHAR(1000)": ({"long_code": {"index": True}}, "4000"),
    "composite index past 3072 bytes": ({"indexes": [["long_code", "code"]]}, "5020"),
}


@pytest.mark.parametrize(("extra", "named"), _REFUSED_ON_MYSQL.values(), ids=_REFUSED_ON_MYSQL)
def test_mysql_refuses_an_index_it_cannot_build(extra, named):
    with pytest.raises(HTTPException, match=named) as exc:
        DocTypeRegistry._validate_index_keys(_doctype(**extra), MysqlDialect())
    assert exc.value.status_code == 422
    assert "IkThing" in exc.value.detail


@pytest.mark.parametrize(("extra", "named"), _REFUSED_ON_MYSQL.values(), ids=_REFUSED_ON_MYSQL)
@pytest.mark.parametrize("dialect", [SqliteDialect(), PostgresDialect()], ids=["sqlite", "pg"])
def test_other_backends_index_anything(dialect, extra, named):
    DocTypeRegistry._validate_index_keys(_doctype(**extra), dialect)


@pytest.mark.parametrize("dialect", [MysqlDialect(), PostgresDialect()], ids=["mysql", "pg"])
def test_seen_is_plain_json_and_takes_no_index(dialect):
    """``_seen`` is ``json`` on PostgreSQL too - no btree operator class."""
    seen = _doctype(track_seen=True, indexes=[["_seen"]])
    with pytest.raises(HTTPException, match="_seen") as exc:
        DocTypeRegistry._validate_index_keys(seen, dialect)
    assert exc.value.status_code == 422
    DocTypeRegistry._validate_index_keys(seen, SqliteDialect())


def test_mysql_takes_what_fits():
    """VARCHAR(255) x 3 + an integer: 3064 bytes - and the implicit indexes
    (``modified_at``) are checked too, without complaint."""
    ok = _doctype(code={"unique": True}, qty={"index": True}, indexes=[["code", "qty"]])
    DocTypeRegistry._validate_index_keys(ok, MysqlDialect())


def test_unindexed_long_text_is_fine_on_mysql():
    DocTypeRegistry._validate_index_keys(_doctype(), MysqlDialect())


def test_a_virtual_doctype_has_no_table_to_check():
    virtual = _doctype(storage="virtual", notes={"unique": True})
    DocTypeRegistry._validate_index_keys(virtual, MysqlDialect())


@pytest.mark.parametrize("doctype", bundled_core_doctypes(), ids=lambda dt: dt.name)
def test_core_doctypes_fit_mysql_keys(doctype):
    """A core DocType is injected past the save checks - it must pass them by itself."""
    DocTypeRegistry._validate_index_fields(doctype)
    DocTypeRegistry._validate_index_keys(doctype, MysqlDialect())
    DocTypeRegistry._validate_index_keys(doctype, PostgresDialect())


_NO_COLUMN = {
    "unique on a field with no column": (
        {"fields": [{"fieldname": "intro", "label": "Intro", "fieldtype": "HTML", "unique": True}]},
        "intro",
    ),
    "index on a virtual field": (
        {
            "fields": [
                {
                    "fieldname": "total",
                    "label": "Total",
                    "fieldtype": "Int",
                    "is_virtual": True,
                    "index": True,
                }
            ]
        },
        "total",
    ),
    "indexes entry with a typo": ({"indexes": [["code", "qtty"]]}, "qtty"),
    "empty indexes entry": ({"indexes": [[]]}, "IkThing"),
}


@pytest.mark.parametrize(("extra", "named"), _NO_COLUMN.values(), ids=_NO_COLUMN)
def test_an_index_needs_a_stored_column(extra, named):
    """Not a bare ``ConstraintColumnNotFoundError`` (a 500) when the table is
    built: a 422 naming the field."""
    data = {"name": "IkThing", "label": "Ik Thing", "module": "core", "fields": _FIELDS}
    data = {**data, **extra}
    with pytest.raises(HTTPException, match=named) as exc:
        DocTypeRegistry._validate_fields(DocType.model_validate(data))
    assert exc.value.status_code == 422


def test_an_index_may_name_standard_and_child_columns():
    child = _doctype(is_child=True, indexes=[["parent_name", "code"], ["modified_at"]])
    DocTypeRegistry._validate_fields(child)
    DocTypeRegistry._validate_fields(_doctype(track_seen=True, indexes=[["_seen"]]))


def test_a_field_named_like_a_system_column_has_no_column_of_its_own():
    """build_table skips it - ``parent_name`` exists only in a child table,
    ``_seen`` only with ``track_seen``."""
    fields = [*_FIELDS, {"fieldname": "parent_name", "label": "Parent", "fieldtype": "Data"}]
    data = {"name": "IkThing", "label": "Ik Thing", "module": "core", "fields": fields}
    for indexes in ([["parent_name"]], [["_seen"]]):
        with pytest.raises(HTTPException) as exc:
            DocTypeRegistry._validate_fields(DocType.model_validate({**data, "indexes": indexes}))
        assert exc.value.status_code == 422


@pytest.mark.parametrize(
    ("sa_type", "size"),
    [
        (CheckBool(), 1),  # TypeDecorators count as what they store
        (IsoDate(), 3),
        (UtcDateTime(), 8),
        (Numeric(18, 6, asdecimal=False), 9),  # 12 digits in 6 bytes + 6 in 3
        (Numeric(10, 2), 5),
        (Numeric(65, 30), 30),
        (Double(), 8),
        (String(100), 400),
        (Time(), 3),  # what a Time field emits: TIME, no fractional seconds
    ],
)
def test_mysql_key_part_sizes(sa_type, size):
    assert MysqlDialect().key_bytes([Column("c", sa_type)]) == size
