"""``DocType.unique_together`` - a unique constraint over several fields.

Created by the schema sync as a partial unique index (a row with an empty
value is left out), refused while rows repeat the values, reported with the
fields' labels when a save breaks it.
"""

import re

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from grunt.db.dialects import dialect_for
from grunt.db.dialects.mysql import MysqlDialect
from grunt.db.dialects.postgresql import PostgresDialect
from grunt.db.dialects.sqlite import SqliteDialect
from grunt.db.schema import read_actual
from grunt.db.schema.diff import text_compared
from grunt.metadata.compiler import (
    compile_doctype_to_table,
    invalidate_table_cache,
    plan_sync,
    sync_table,
    unique_together_name,
)
from grunt.metadata.doctype import DocType
from grunt.metadata.field import DocField
from grunt.metadata.registry import DocTypeRegistry

_ALLOCATION = {
    "name": "UtAllocation",
    "label": "Ut Allocation",
    "module": "core",
    "fields": [
        {"fieldname": "employee", "label": "Employee", "fieldtype": "Data"},
        {"fieldname": "year", "label": "Ut Year", "fieldtype": "Int"},
        {"fieldname": "days", "label": "Days", "fieldtype": "Int"},
    ],
}
_UNIQUE = {"unique_together": [["employee", "year"]]}
_TABLE = "grunt_core_ut_allocation"
_INDEX = unique_together_name(_TABLE, ["employee", "year"])


async def _save(ctx, data: dict, *, new: bool) -> None:
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**data, **({"__is_new": True} if new else {})})
    await ctx.db._session().commit()


async def _unique_indexes(engine) -> dict[str, list[str]]:
    """The table's unique indexes, read as the schema sync reads them. Not a
    bare ``inspect().get_indexes()``: on a pooled SQLite connection whose
    cached schema predates the table, its first call returned nothing."""
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, _TABLE)
    assert actual is not None
    return {name: list(cols) for name, cols in actual.unique_indexes.items()}


@pytest.fixture
async def allocation(ctx):
    await _save(ctx, {**_ALLOCATION, **_UNIQUE}, new=True)


@pytest.mark.asyncio
async def test_sync_creates_the_index_once(engine, allocation):
    assert (await _unique_indexes(engine))[_INDEX] == ["employee", "year"]
    table = compile_doctype_to_table(DocType.model_validate({**_ALLOCATION, **_UNIQUE}))
    async with engine.connect() as conn:
        assert await conn.run_sync(lambda c: plan_sync(c, table)) == []


@pytest.mark.asyncio
async def test_a_repeated_pair_is_refused_naming_the_fields(ctx, allocation):
    await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2027})
    await ctx.new_doc("UtAllocation", {"employee": "B", "year": 2026})

    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026, "days": 3})
    assert exc.value.status_code == 409
    detail = str(exc.value.detail)
    assert "Employee" in detail and "Ut Year" in detail


@pytest.mark.asyncio
async def test_rows_with_an_empty_value_are_left_out(ctx, engine, allocation):
    await ctx.new_doc("UtAllocation", {"employee": "A"})
    await ctx.new_doc("UtAllocation", {"employee": "A"})
    await ctx.new_doc("UtAllocation", {"employee": "", "year": 2026})
    if dialect_for(engine).partial_unique:
        await ctx.new_doc("UtAllocation", {"employee": "", "year": 2026})
    else:  # MySQL has no partial indexes: '' is a value there, only NULL is empty
        with pytest.raises(HTTPException) as exc:
            await ctx.new_doc("UtAllocation", {"employee": "", "year": 2026})
        assert exc.value.status_code == 409
        return  # the refused insert has ended the transaction's savepoint
    rows = await ctx.db._session().execute(text(f"SELECT COUNT(*) FROM {_TABLE}"))
    assert rows.scalar() == 4


@pytest.mark.asyncio
async def test_added_over_duplicates_is_refused_then_added_once_fixed(ctx, engine):
    await _save(ctx, _ALLOCATION, new=True)
    first = await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.db._session().commit()

    with pytest.raises(Exception, match=r"\(.A., 2026\)"):
        await _save(ctx, {**_ALLOCATION, **_UNIQUE}, new=False)
    await ctx.db._session().rollback()
    assert _INDEX not in await _unique_indexes(engine)

    await ctx.save_doc("UtAllocation", first["name"], {"year": 2025})
    await _save(ctx, {**_ALLOCATION, **_UNIQUE}, new=False)
    assert _INDEX in await _unique_indexes(engine)


@pytest.mark.asyncio
async def test_the_doctype_form_save_lists_the_duplicates(ctx):
    """Saved from the DocType form (the document path, not save_doctype): a
    409 DUPLICATE_DATA whose detail names the columns, values and records -
    for Studio to link the records to fix."""
    from grunt.errors import APIError

    await _save(ctx, _ALLOCATION, new=True)
    first = await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    second = await ctx.new_doc("UtAllocation", {"employee": "A", "year": 2026})
    await ctx.db._session().commit()

    with pytest.raises(APIError) as exc:
        await ctx.save_doc("DocType", "UtAllocation", _UNIQUE)
    await ctx.db._session().rollback()
    assert exc.value.status_code == 409
    assert exc.value.code == "DUPLICATE_DATA"
    (detail,) = exc.value.details
    assert detail["columns"] == ["employee", "year"]
    (dup,) = detail["duplicates"]
    assert dup["value"] == ["A", 2026]
    assert sorted(dup["ids"]) == sorted([first["name"], second["name"]])


@pytest.mark.asyncio
async def test_removed_entry_drops_the_index(ctx, engine, allocation):
    await _save(ctx, _ALLOCATION, new=False)
    assert _INDEX not in await _unique_indexes(engine)


@pytest.mark.asyncio
async def test_a_child_table_may_be_unique_per_parent(ctx):
    child = {
        "name": "UtLine",
        "label": "Ut Line",
        "module": "core",
        "is_child": True,
        "fields": [{"fieldname": "item", "label": "Item", "fieldtype": "Data"}],
        "unique_together": [["parent_doctype", "parent_name", "parent_field", "item"]],
    }
    parent = {
        "name": "UtOrder",
        "label": "Ut Order",
        "module": "core",
        "fields": [
            {"fieldname": "lines", "label": "Lines", "fieldtype": "Table", "options": "UtLine"}
        ],
    }
    await _save(ctx, child, new=True)
    await _save(ctx, parent, new=True)
    await ctx.new_doc("UtOrder", {"lines": [{"item": "x"}, {"item": "y"}]})
    await ctx.new_doc("UtOrder", {"lines": [{"item": "x"}]})
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("UtOrder", {"lines": [{"item": "x"}, {"item": "x"}]})
    assert exc.value.status_code == 409
    # the child DocType's field, not the parent's columns
    assert "Item" in str(exc.value.detail)
    assert "parent" not in str(exc.value.detail)


def _with(entry: list[str], **extra) -> DocType:
    fields = [
        *_ALLOCATION["fields"],
        {"fieldname": "notes", "label": "Notes", "fieldtype": "LongText"},
    ]
    return DocType.model_validate(
        {**_ALLOCATION, "fields": fields, "unique_together": [entry], **extra}
    )


@pytest.mark.parametrize("dialect", [SqliteDialect(), PostgresDialect()])
def test_any_column_fits_a_key_elsewhere(dialect):
    DocTypeRegistry._validate_index_keys(_with(["employee", "notes"]), dialect)


def test_mysql_cannot_index_long_text():
    """A TEXT column takes part in a MySQL key only by a prefix: refused before
    the sync, with the field named - not a bare database error."""
    with pytest.raises(HTTPException, match="notes") as exc:
        DocTypeRegistry._validate_index_keys(_with(["employee", "notes"]), MysqlDialect())
    assert exc.value.status_code == 422
    DocTypeRegistry._validate_index_keys(_with(["employee", "year"]), MysqlDialect())


def test_mysql_refuses_a_key_past_3072_bytes():
    """A child row unique per parent: three VARCHAR(255) ``parent_*`` columns
    and a field are 4 x 1020 bytes in utf8mb4."""
    child = _with(["parent_name", "parent_doctype", "parent_field", "employee"], is_child=True)
    with pytest.raises(HTTPException, match="4080") as exc:
        DocTypeRegistry._validate_index_keys(child, MysqlDialect())
    assert exc.value.status_code == 422
    # three of them and a number fit: 3060 + 4
    DocTypeRegistry._validate_index_keys(
        _with(["parent_name", "parent_doctype", "parent_field", "year"], is_child=True),
        MysqlDialect(),
    )


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        (["employee"], re.escape("['employee']")),
        (["employee", "employee"], re.escape("['employee', 'employee']")),
        (["employee", "yaer"], "yaer"),
        (["employee", "owner"], "owner"),
        (["employee", "parent_name"], "parent_name"),
    ],
)
def test_a_bad_entry_is_refused(entry, error):
    dt = DocType.model_validate({**_ALLOCATION, "unique_together": [entry]})
    with pytest.raises(HTTPException, match=error) as exc:
        DocTypeRegistry._validate_fields(dt)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_a_number_column_is_not_compared_with_empty_text(engine):
    """PostgreSQL refuses ``year != ''`` on an integer column - the index and
    the duplicate check compare only text columns with ``''``."""
    dt = DocType(
        name="UtNumbers",
        label="Numbers",
        module="test",
        fields=[
            DocField(fieldname="year", label="Year", fieldtype="Int"),
            DocField(fieldname="day", label="Day", fieldtype="Date"),
        ],
    )
    await sync_table(dt, engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO grunt_test_ut_numbers (name, owner, year) "
                "VALUES ('a', 'x', 1), ('b', 'x', 2)"
            )
        )
    invalidate_table_cache(dt.name)
    await sync_table(dt.model_copy(update={"unique_together": [["year", "day"]]}), engine)
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, "grunt_test_ut_numbers")
    assert actual is not None
    name = unique_together_name("grunt_test_ut_numbers", ["year", "day"])
    assert name in actual.unique_indexes


def test_names_keep_field_boundaries():
    """A unique field ``a_b`` and the pair ``a``, ``b`` - or two pairs that
    join to the same text - get different index names."""
    from grunt.metadata.compiler import index_name

    single = f"uq_{_TABLE}_a_b"
    pair = unique_together_name(_TABLE, ["a", "b"])
    assert pair != single
    assert unique_together_name(_TABLE, ["a_b", "c"]) != unique_together_name(_TABLE, ["a", "b_c"])
    long = unique_together_name(_TABLE, ["x" * 40, "y" * 40])
    assert len(long.encode()) <= 63
    assert long != unique_together_name(_TABLE, ["x" * 40, "y" * 41])
    assert index_name(_TABLE, "a", "b") == f"ix_{_TABLE}_a_b"


@pytest.mark.asyncio
async def test_a_unique_field_and_a_pair_over_the_same_name_both_exist(ctx, engine):
    data = {
        "name": "UtClash",
        "label": "Ut Clash",
        "module": "core",
        "fields": [
            {"fieldname": "a", "label": "A", "fieldtype": "Data"},
            {"fieldname": "b", "label": "B", "fieldtype": "Data"},
            {"fieldname": "a_b", "label": "A B", "fieldtype": "Data", "unique": True},
        ],
        "unique_together": [["a", "b"]],
    }
    await _save(ctx, data, new=True)
    table = "grunt_core_ut_clash"
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, table)
    assert actual is not None
    names = set(actual.unique_indexes) | set(actual.uniques)
    assert {f"uq_{table}_a_b", unique_together_name(table, ["a", "b"])} <= names


@pytest.mark.asyncio
async def test_a_column_changing_type_is_checked_as_it_is_now(engine):
    """``qty`` turns from Int into Data in the same sync that adds the pair:
    the duplicate check runs before the type change - PostgreSQL would refuse
    ``qty != ''`` on the integer column."""
    fields = [DocField(fieldname="code", label="Code", fieldtype="Data")]
    dt = DocType(
        name="UtRetype",
        label="Retype",
        module="test",
        fields=[*fields, DocField(fieldname="qty", label="Qty", fieldtype="Int")],
    )
    await sync_table(dt, engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO grunt_test_ut_retype (name, owner, code, qty) "
                "VALUES ('a', 'x', 'A', 1), ('b', 'x', 'A', 2)"
            )
        )
    changed = dt.model_copy(
        update={
            "fields": [*fields, DocField(fieldname="qty", label="Qty", fieldtype="Data")],
            "unique_together": [["qty", "code"]],
        }
    )
    invalidate_table_cache(dt.name)
    await sync_table(changed, engine, rebuild=True)
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, "grunt_test_ut_retype")
    assert actual is not None
    assert unique_together_name("grunt_test_ut_retype", ["qty", "code"]) in actual.unique_indexes


def test_a_shortened_name_keeps_the_table_apart():
    """Two long table names that start the same: the part cut off to fit 63
    bytes must not make their indexes over the same fields one name."""
    first = unique_together_name("grunt_" + "a" * 45 + "x", ["code", "year"])
    second = unique_together_name("grunt_" + "a" * 45 + "y", ["code", "year"])
    assert len(first.encode()) <= 63
    assert first != second


class _MysqlOnSqlite(MysqlDialect):
    """MySQL's rules, run on SQLite - its GROUP_CONCAT ... SEPARATOR is not SQLite's."""

    def group_concat_sql(self, expr: str) -> str:
        return SqliteDialect().group_concat_sql(expr)


@pytest.mark.parametrize(("dialect", "found"), [(SqliteDialect(), 0), (_MysqlOnSqlite(), 1)])
def test_an_empty_backfill_is_checked_where_the_index_compares_it(dialect, found):
    """A new column filled with ``''``: the partial index leaves every row out,
    MySQL's plain index compares them - the check must find the pair there."""
    from sqlalchemy import Column, MetaData, String, Table, create_engine

    from grunt.db.schema.apply import _duplicates
    from grunt.db.schema.changes import AddUnique

    table = Table(
        "ut_backfill",
        MetaData(),
        Column("name", String(20), primary_key=True),
        Column("code", String(20)),
        Column("tag", String(20)),
    )
    change = AddUnique(table=table, name="uq_ut_backfill", columns=("code", "tag"))
    with create_engine("sqlite://").connect() as conn:
        conn.execute(text("CREATE TABLE ut_backfill (name TEXT PRIMARY KEY, code TEXT)"))
        conn.execute(text("INSERT INTO ut_backfill VALUES ('a', 'A'), ('b', 'A')"))
        duplicates = _duplicates(conn, dialect, change, {"tag": ""}, {})
    assert len(duplicates) == found
    if found:
        assert duplicates[0]["value"] == ("A", "")


@pytest.mark.asyncio
async def test_a_column_turning_into_a_number_keeps_its_empty_text(engine):
    """``qty`` turns from Data into Int in the same sync that adds the pair:
    the index over a number compares ``''``, so the check must too - not leave
    those rows out as the text column now would."""
    from grunt.db.schema.apply import DuplicateDataError

    fields = [DocField(fieldname="code", label="Code", fieldtype="Data")]
    dt = DocType(
        name="UtRetypeNum",
        label="Retype Num",
        module="test",
        fields=[*fields, DocField(fieldname="qty", label="Qty", fieldtype="Data")],
    )
    await sync_table(dt, engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO grunt_test_ut_retype_num (name, owner, code, qty) "
                "VALUES ('a', 'x', 'A', ''), ('b', 'x', 'A', '')"
            )
        )
    changed = dt.model_copy(
        update={
            "fields": [*fields, DocField(fieldname="qty", label="Qty", fieldtype="Int")],
            "unique_together": [["qty", "code"]],
        }
    )
    invalidate_table_cache(dt.name)
    with pytest.raises(DuplicateDataError):
        await sync_table(changed, engine, rebuild=True)


@pytest.mark.asyncio
async def test_a_child_field_named_parent_something_is_named_in_the_message(ctx):
    """Only the structural ``parent_*`` columns are hidden - a field of the
    child DocType that starts with ``parent_`` is the user's own."""
    child = {
        "name": "UtPartLine",
        "label": "Ut Part Line",
        "module": "core",
        "is_child": True,
        "fields": [
            {"fieldname": "parent_code", "label": "Parent Code", "fieldtype": "Data"},
            {"fieldname": "item", "label": "Item", "fieldtype": "Data"},
        ],
        "unique_together": [
            ["parent_doctype", "parent_name", "parent_field", "parent_code", "item"]
        ],
    }
    parent = {
        "name": "UtPartOrder",
        "label": "Ut Part Order",
        "module": "core",
        "fields": [
            {"fieldname": "lines", "label": "Lines", "fieldtype": "Table", "options": "UtPartLine"}
        ],
    }
    await _save(ctx, child, new=True)
    await _save(ctx, parent, new=True)
    row = {"parent_code": "P", "item": "x"}
    with pytest.raises(HTTPException) as exc:
        await ctx.new_doc("UtPartOrder", {"lines": [row, dict(row)]})
    assert exc.value.status_code == 409
    assert "Parent Code" in str(exc.value.detail)
    assert "Item" in str(exc.value.detail)


def _pair(name: str, *fields: DocField, **extra) -> DocType:
    """A DocType of *fields*: a text ``code`` and one more."""
    return DocType(name=name, label=name, module="test", fields=list(fields), **extra)


_CODE = DocField(fieldname="code", label="Code", fieldtype="Data")
_YEAR = DocField(fieldname="year", label="Year", fieldtype="Int")


@pytest.mark.asyncio
async def test_a_number_turned_into_text_leaves_its_empty_text_out(engine):
    """The index made while ``qty`` was a number does not know ``''`` as empty -
    it is replaced once the column holds text, its name staying the same."""
    number = DocField(fieldname="qty", label="Qty", fieldtype="Int")
    dt = _pair("UtToText", _CODE, number, unique_together=[["qty", "code"]])
    await sync_table(dt, engine)
    as_text = DocField(fieldname="qty", label="Qty", fieldtype="Data")
    changed = dt.model_copy(update={"fields": [_CODE, as_text]})
    invalidate_table_cache(dt.name)
    await sync_table(changed, engine, rebuild=True)
    table = compile_doctype_to_table(changed)
    async with engine.connect() as conn:
        assert await conn.run_sync(lambda c: plan_sync(c, table)) == []
    if not dialect_for(engine).partial_unique:
        return
    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"INSERT INTO {table.name} (name, owner, code, qty) "
                "VALUES ('a', 'x', 'A', ''), ('b', 'x', 'A', '')"
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("swap", [False, True])
async def test_text_turned_into_a_number_replaces_the_index(engine, swap):
    """The index made while ``qty`` was text leaves its ``''`` out - over a
    number ``''`` is a value. *swap*: ``code`` goes the other way in the same
    sync, so the WHERE still names as many columns."""

    def field(name: str, number: bool) -> DocField:
        return DocField(fieldname=name, label=name, fieldtype="Int" if number else "Data")

    if engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL refuses to turn text into a number in place")
    dt = _pair("UtToNum", field("code", swap), field("qty", False))
    dt = dt.model_copy(update={"unique_together": [["qty", "code"]]})
    await sync_table(dt, engine)
    changed = dt.model_copy(update={"fields": [field("code", False), field("qty", True)]})
    invalidate_table_cache(dt.name)
    await sync_table(changed, engine, rebuild=True)
    table = compile_doctype_to_table(changed)
    async with engine.connect() as conn:
        assert await conn.run_sync(lambda c: plan_sync(c, table)) == []
        actual = await conn.run_sync(read_actual, table.name)
    assert actual is not None
    [name] = [n for n, cols in actual.unique_indexes.items() if cols == ("qty", "code")]
    if dialect_for(engine).partial_unique:
        assert text_compared(actual.unique_where[name]) == {"code"}


@pytest.mark.asyncio
async def test_text_turned_into_a_number_over_empty_duplicates_is_refused(engine):
    """Two records with an empty ``qty`` were fine as text - as a number they
    collide, and the sync says so instead of keeping the old index."""
    from grunt.db.schema.apply import DuplicateDataError

    if engine.dialect.name != "sqlite":
        pytest.skip("only SQLite keeps '' in a number column")
    dt = _pair("UtToNumDup", _CODE, DocField(fieldname="qty", label="Qty", fieldtype="Data"))
    dt = dt.model_copy(update={"unique_together": [["qty", "code"]]})
    await sync_table(dt, engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO grunt_test_ut_to_num_dup (name, owner, code, qty) "
                "VALUES ('a', 'x', 'A', ''), ('b', 'x', 'A', '')"
            )
        )
    number = DocField(fieldname="qty", label="Qty", fieldtype="Int")
    invalidate_table_cache(dt.name)
    with pytest.raises(DuplicateDataError) as exc:
        await sync_table(dt.model_copy(update={"fields": [_CODE, number]}), engine, rebuild=True)
    assert sorted(exc.value.duplicates[0]["ids"]) == ["a", "b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [44, 51, 57])
async def test_a_removed_entry_of_a_long_table_name_drops_the_index(engine, length):
    """The index name is cut to 63 bytes - for a long table name before the end
    of ``uq_<table>_``: it is still ours to drop."""
    table = "grunt_" + "t" * (length - 6)
    dt = _pair(
        f"UtLong{length}",
        _CODE,
        _YEAR,
        table_name=table,
        unique_together=[["code", "year"]],
        indexes=[["year", "code"]],
    )
    await sync_table(dt, engine)
    bare = dt.model_copy(update={"unique_together": [], "indexes": []})
    invalidate_table_cache(dt.name)
    await sync_table(bare, engine, drop_indexes=True)
    async with engine.connect() as conn:
        actual = await conn.run_sync(read_actual, table)
    assert actual is not None
    assert actual.unique_indexes == {}
    assert ("year", "code") not in actual.indexes.values()


@pytest.mark.asyncio
async def test_every_duplicate_is_listed(engine):
    """MySQL cuts GROUP_CONCAT at 1024 bytes unless the session allows more."""
    from grunt.db.schema.apply import DuplicateDataError

    dt = _pair("UtMany", _CODE, _YEAR)
    await sync_table(dt, engine)
    names = [f"record-{i:04d}-{'n' * 20}" for i in range(100)]
    insert = "INSERT INTO grunt_test_ut_many (name, owner, code, year) VALUES (:n, 'x', 'A', 1)"
    async with engine.begin() as conn:
        await conn.execute(text(insert), [{"n": n} for n in names])
    invalidate_table_cache(dt.name)
    with pytest.raises(DuplicateDataError) as exc:
        await sync_table(dt.model_copy(update={"unique_together": [["code", "year"]]}), engine)
    assert sorted(exc.value.duplicates[0]["ids"]) == names


@pytest.mark.asyncio
async def test_an_index_over_a_column_that_stays_long_is_refused(engine):
    """A shortening that would cut stored values is skipped - on MySQL the
    column's real length may then not fit the key the definition asks for."""
    from grunt.errors import APIError

    dt = _pair("UtKept", _CODE.model_copy(update={"max_length": 1000}), _YEAR)
    await sync_table(dt, engine)
    insert = "INSERT INTO grunt_test_ut_kept (name, owner, code, year) VALUES ('a', 'x', :c, 1)"
    async with engine.begin() as conn:
        await conn.execute(text(insert), {"c": "z" * 800})
    short = _CODE.model_copy(update={"max_length": 100})
    changed = dt.model_copy(
        update={"fields": [short, _YEAR], "unique_together": [["code", "year"]]}
    )
    invalidate_table_cache(dt.name)
    if dialect_for(engine).max_key_bytes is None:
        await sync_table(changed, engine)
        return
    with pytest.raises(APIError) as exc:
        await sync_table(changed, engine)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_a_retype_check_does_not_round_twice(engine):
    """``1.49999999996`` becomes ``1``, not a duplicate of ``2``."""
    dt = _pair("UtRound", _CODE, DocField(fieldname="qty", label="Qty", fieldtype="Float"))
    await sync_table(dt, engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO grunt_test_ut_round (name, owner, code, qty) "
                "VALUES ('a', 'x', 'A', 1.49999999996), ('b', 'x', 'A', 2)"
            )
        )
    whole = DocField(fieldname="qty", label="Qty", fieldtype="Int")
    changed = dt.model_copy(update={"fields": [_CODE, whole], "unique_together": [["code", "qty"]]})
    invalidate_table_cache(dt.name)
    await sync_table(changed, engine, rebuild=True)
