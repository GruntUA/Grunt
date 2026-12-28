"""``grunt.db.schema`` against a real database - the plan applied by the dialect.

Runs on the test backend (SQLite, or PostgreSQL with ``TEST_DATABASE_URL``).
"""

import importlib
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa

from grunt.db.dialects import dialect_for
from grunt.db.schema import AlterType, diff, read_actual
from grunt.db.schema.apply import DuplicateDataError, apply, check

NAME = "grunt_test_schema_item"


def _table(
    *, qty_type: Callable[[], Any] = sa.Integer, unique=True, index=True, extra=()
) -> sa.Table:
    meta = sa.MetaData()
    status = sa.Column("status", sa.String(140))
    status.info["backfill_default"] = "Open"
    items = [
        sa.Column("name", sa.String(255), primary_key=True),
        sa.Column("qty", qty_type()),
        sa.Column("code", sa.String(140)),
        status,
        *extra,
    ]
    if unique:
        items.append(sa.UniqueConstraint("code", name=f"uq_{NAME}_code"))
    if index:
        items.append(sa.Index(f"ix_{NAME}_status", "status"))
    return sa.Table(NAME, meta, *items)


async def _sync(engine, table, **kw) -> list:
    """Plan *table* against the database, check and apply it; returns the plan."""
    rebuild = kw.pop("rebuild", False)

    def run(conn):
        dialect = dialect_for(conn)
        changes = diff(
            table,
            read_actual(conn, NAME),
            sa_dialect=conn.dialect,
            can_alter_type=dialect.can_alter_column_type,
            **kw,
        )
        apply(conn, dialect, check(conn, dialect, changes, rebuild=rebuild), rebuild=rebuild)
        return changes

    async with engine.begin() as conn:
        return await conn.run_sync(run)


async def _actual(engine):
    async with engine.connect() as conn:
        return await conn.run_sync(read_actual, NAME)


async def _rows(engine, sql: str) -> list:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.text(sql))).all())


@pytest.fixture
async def engine(engine):
    yield engine
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"DROP TABLE IF EXISTS {NAME}"))


@pytest.mark.asyncio
async def test_create_then_nothing_to_do(engine):
    await _sync(engine, _table())
    assert await _sync(engine, _table()) == []


@pytest.mark.asyncio
async def test_added_column_is_backfilled(engine):
    meta = sa.MetaData()
    sa.Table(NAME, meta, sa.Column("name", sa.String(255), primary_key=True))
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
        await conn.execute(sa.text(f"INSERT INTO {NAME} (name) VALUES ('a')"))

    await _sync(engine, _table(unique=False, index=False))
    assert await _rows(engine, f"SELECT status FROM {NAME}") == [("Open",)]


@pytest.mark.asyncio
async def test_unique_over_duplicates_is_refused_and_nothing_changes(engine):
    await _sync(engine, _table(unique=False))
    async with engine.begin() as conn:
        await conn.execute(
            sa.text(f"INSERT INTO {NAME} (name, code) VALUES ('a', 'X'), ('b', 'X')")
        )
        await conn.execute(sa.text(f"INSERT INTO {NAME} (name, code) VALUES ('c', ''), ('d', '')"))

    with pytest.raises(DuplicateDataError) as exc:
        await _sync(engine, _table())
    assert exc.value.duplicates[0]["value"] == "X"
    assert f"uq_{NAME}_code" not in (await _actual(engine)).unique_indexes


@pytest.mark.asyncio
async def test_unique_leaves_empty_values_out(engine):
    await _sync(engine, _table(unique=False))
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"INSERT INTO {NAME} (name, code) VALUES ('c', ''), ('d', '')"))
    await _sync(engine, _table())
    assert f"uq_{NAME}_code" in (await _actual(engine)).unique_indexes


async def _bare_table_with_rows(engine, *names: str) -> None:
    """The table before ``code``/``status`` existed (as a field added by an app's
    ``doctype_ext`` to a table that already has rows)."""
    meta = sa.MetaData()
    sa.Table(NAME, meta, sa.Column("name", sa.String(255), primary_key=True))
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
        for n in names:
            await conn.execute(sa.text(f"INSERT INTO {NAME} (name) VALUES ('{n}')"))


@pytest.mark.asyncio
async def test_unique_on_a_column_added_by_the_same_migrate(engine):
    """The duplicate check used to query the column before it was added."""
    await _bare_table_with_rows(engine, "a", "b")
    await _sync(engine, _table(index=False))
    assert f"uq_{NAME}_code" in (await _actual(engine)).unique_indexes


def _backfilled_unique(value: str) -> sa.Table:
    meta = sa.MetaData()
    code = sa.Column("code", sa.String(140))
    code.info["backfill_default"] = value
    return sa.Table(
        NAME,
        meta,
        sa.Column("name", sa.String(255), primary_key=True),
        code,
        sa.UniqueConstraint("code", name=f"uq_{NAME}_code"),
    )


@pytest.mark.asyncio
async def test_unique_new_column_backfilled_into_several_rows_is_refused(engine):
    await _bare_table_with_rows(engine, "a", "b")
    with pytest.raises(DuplicateDataError) as exc:
        await _sync(engine, _backfilled_unique("X"))
    assert exc.value.duplicates[0]["value"] == "X"
    assert sorted(exc.value.duplicates[0]["ids"]) == ["a", "b"]
    assert "code" not in (await _actual(engine)).columns


@pytest.mark.asyncio
async def test_unique_new_column_backfilled_into_one_row_is_fine(engine):
    await _bare_table_with_rows(engine, "a")
    await _sync(engine, _backfilled_unique("X"))
    assert await _rows(engine, f"SELECT code FROM {NAME}") == [("X",)]


@pytest.mark.asyncio
async def test_stale_index_is_dropped_only_when_asked(engine):
    old = sa.Column("old", sa.Integer)
    await _sync(engine, _table(extra=[old, sa.Index(f"ix_{NAME}_old", "old")]))
    current = _table(extra=[sa.Column("old", sa.Integer)])

    await _sync(engine, current)
    assert f"ix_{NAME}_old" in (await _actual(engine)).indexes

    await _sync(engine, current, drop_indexes=True)
    assert f"ix_{NAME}_old" not in (await _actual(engine)).indexes


@pytest.mark.asyncio
async def test_dropped_column_takes_its_index_first(engine):
    legacy = sa.Column("legacy", sa.Integer)
    await _sync(engine, _table(extra=[legacy, sa.Index(f"ix_{NAME}_legacy", "legacy")]))
    await _sync(engine, _table(), drop_columns=True)
    actual = await _actual(engine)
    assert "legacy" not in actual.columns
    assert f"ix_{NAME}_legacy" not in actual.indexes


@pytest.mark.asyncio
async def test_type_change_keeps_the_rows(engine):
    await _sync(engine, _table(qty_type=sa.Integer))
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"INSERT INTO {NAME} (name, qty, code) VALUES ('a', 7, 'X')"))

    plan = await _sync(engine, _table(qty_type=lambda: sa.String(140)), rebuild=True)
    assert [type(c) for c in plan] == [AlterType]
    actual = await _actual(engine)
    assert isinstance(actual.columns["qty"], sa.String)
    assert await _rows(engine, f"SELECT qty, code FROM {NAME}") == [("7", "X")]
    # indexes and the unique survive a rebuild
    assert f"ix_{NAME}_status" in actual.indexes
    assert f"uq_{NAME}_code" in actual.uniques | actual.unique_indexes


@pytest.mark.asyncio
@pytest.mark.parametrize(("longest", "length"), [(100, 140), (200, 255)])
async def test_a_shorter_string_length_is_applied_unless_the_data_is_longer(
    engine, longest, length
):
    async with engine.connect() as conn:
        if not dialect_for(conn).can_alter_column_type:
            pytest.skip("SQLite does not enforce a VARCHAR length")
    await _sync(engine, _table(qty_type=lambda: sa.String(255)))
    async with engine.begin() as conn:
        await conn.execute(
            sa.text(f"INSERT INTO {NAME} (name, qty) VALUES ('a', :v)"), {"v": "x" * longest}
        )

    plan = await _sync(engine, _table(qty_type=lambda: sa.String(140)))
    assert [type(c) for c in plan] == [AlterType]
    assert (await _actual(engine)).columns["qty"].length == length


@pytest.mark.asyncio
async def test_a_rebuild_waits_for_migrate(engine):
    await _sync(engine, _table(qty_type=sa.Integer))
    async with engine.connect() as conn:
        can_alter = dialect_for(conn).can_alter_column_type
    await _sync(engine, _table(qty_type=lambda: sa.String(140)))  # not allowed to rebuild
    changed = isinstance((await _actual(engine)).columns["qty"], sa.String)
    assert changed is can_alter  # PostgreSQL alters in place; SQLite waits


@pytest.mark.asyncio
async def test_migrate_dry_run_prints_the_plan(ctx, engine):
    from grunt.api.v1.meta import save_doctype
    from grunt.metadata.compiler import invalidate_table_cache, preview_sync
    from grunt.metadata.field import DocField

    await save_doctype(
        doctype_data={
            "name": "SchemaPlanItem",
            "label": "Schema Plan Item",
            "module": "core",
            "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
            "__is_new": True,
        }
    )
    await ctx.db._session().commit()
    meta = await ctx.get_meta("SchemaPlanItem")
    assert await preview_sync(meta.doc, engine) == []

    changed = meta.doc.model_copy(deep=True)
    changed.fields.append(DocField(fieldname="rank", label="Rank", fieldtype="Int", index=True))
    invalidate_table_cache("SchemaPlanItem")
    try:
        lines = await preview_sync(changed, engine)
    finally:
        invalidate_table_cache("SchemaPlanItem")
    table = meta.table_name
    assert lines == [f"add column {table}.rank", f"add index ix_{table}_rank"]

    # through the migrate session's own connection (a second one would wait for its lock)
    invalidate_table_cache("SchemaPlanItem")
    try:
        through_session = await preview_sync(changed, session=ctx.db._session())
    finally:
        invalidate_table_cache("SchemaPlanItem")
    assert through_session == lines


@pytest.mark.asyncio
async def test_a_fresh_schema_needs_no_changes(ctx, engine):
    """Every DocType's table, just created, plans nothing - a type the backend
    reflects differently from how it compiles would be ALTERed on every sync."""
    from grunt.metadata.compiler import preview_sync
    from grunt.metadata.registry import doctype_registry

    planned = {}
    tables = [dt for dt in await doctype_registry.list_all() if dt.has_table]
    assert len(tables) > 50  # the core's DocTypes, not a handful
    for dt in tables:
        if lines := await preview_sync(dt, engine):
            planned[dt.name] = lines
    assert planned == {}


def _fresh_site(tmp_path, monkeypatch):
    """The folder of a site ``fresh`` whose database is still empty."""
    import json

    from grunt.db import write_intent
    from grunt.site.manager import site_manager

    importlib.import_module("grunt.tasks.worker")  # its hook boots the sites on broker.startup()

    site = tmp_path / "sites" / "fresh"
    site.mkdir(parents=True)
    (site / ".env").write_text("DATABASE_URL=sqlite+aiosqlite:///./grunt.db\n")
    (site / "grunt.site").write_text(json.dumps({"installed_apps": ["grunt"]}))
    monkeypatch.setattr(site_manager, "sites_dir", tmp_path / "sites")
    monkeypatch.setattr(site_manager, "engines", {})
    monkeypatch.setattr(site_manager, "session_makers", {})
    monkeypatch.setattr(write_intent, "_process_default", write_intent._process_default)
    return site


def test_migrate_dry_run_on_a_fresh_database(tmp_path, monkeypatch):
    """No DocType table to read definitions from: the plan is the bundled core
    JSON - every table created - and the database stays empty."""
    from click.testing import CliRunner

    from grunt.cli.db import db_migrate

    site = _fresh_site(tmp_path, monkeypatch)
    result = CliRunner().invoke(db_migrate, ["--dry-run", "--site", "fresh"])

    assert result.exit_code == 0, result.output
    assert "fresh database" in result.output
    assert "DocType: create table grunt_metadata_doc_type" in result.output
    assert "Dry run complete - nothing changed." in result.output
    assert not (site / ".reload_meta").exists()
    db = site / "grunt.db"
    if db.exists():
        engine = sa.create_engine(f"sqlite:///{db}")
        try:
            assert sa.inspect(engine).get_table_names() == []
        finally:
            engine.dispose()


def test_migrate_dry_run_before_the_base_column(tmp_path, monkeypatch, caplog):
    """A DocType table from before ``base``: the plan adds the column, and the
    core JSON is still merged into the stored definitions."""
    from click.testing import CliRunner

    from grunt.cli.db import db_migrate
    from grunt.metadata.compiler import build_table
    from grunt.metadata.store import bootstrap_doctype

    site = _fresh_site(tmp_path, monkeypatch)
    old = bootstrap_doctype().model_copy(deep=True)
    old.fields = [f for f in old.fields if f.fieldname != "base"]
    table = build_table(old, sa.MetaData())
    engine = sa.create_engine(f"sqlite:///{site / 'grunt.db'}")
    try:
        with engine.begin() as conn:
            table.create(conn)
            conn.execute(
                sa.insert(table).values(
                    name=old.name, owner="system", definition=old.model_dump(mode="json")
                )
            )

        result = CliRunner().invoke(db_migrate, ["--dry-run", "--site", "fresh"])

        assert result.exit_code == 0, result.output
        assert "DocType: add column grunt_metadata_doc_type.base" in result.output
        assert "startup.core_doctype_failed" not in caplog.text
        columns = {c["name"] for c in sa.inspect(engine).get_columns(table.name)}
        assert "base" not in columns
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_duplicate_names_holding_a_comma_stay_whole(engine):
    """The names are joined with a character no name holds - a comma split
    ``part,one`` into two names that do not exist."""
    await _bare_table_with_rows(engine, "part,one", "part,two")
    with pytest.raises(DuplicateDataError) as exc:
        await _sync(engine, _backfilled_unique("X"))
    assert sorted(exc.value.duplicates[0]["ids"]) == ["part,one", "part,two"]
    assert exc.value.details[0]["duplicates"][0]["ids"] == exc.value.duplicates[0]["ids"]


def test_duplicate_details_are_json():
    """A Float group of inf / nan: JSON has neither - the 409 would not render."""
    import json

    err = DuplicateDataError(
        NAME, f"uq_{NAME}_x", ["x", "y"], [{"value": (float("inf"), 2), "ids": ["a", "b"]}]
    )
    json.dumps(err.details, allow_nan=False)
    assert err.details[0]["duplicates"][0]["value"] == ["inf", 2]


def _unique_qty(qty_type: Callable[[], Any]) -> sa.Table:
    unique = sa.UniqueConstraint("qty", name=f"uq_{NAME}_qty")
    return _table(qty_type=qty_type, unique=False, index=False, extra=[unique])


async def _backend(engine) -> str:
    async with engine.connect() as conn:
        return conn.dialect.name


async def _text_qty_rows(engine, *values: str) -> None:
    await _sync(engine, _table(qty_type=lambda: sa.String(140), unique=False, index=False))
    async with engine.begin() as conn:
        for i, value in enumerate(values):
            await conn.execute(
                sa.text(f"INSERT INTO {NAME} (name, qty) VALUES (:n, :v)"),
                {"n": f"r{i}", "v": value},
            )


@pytest.mark.asyncio
async def test_a_retyped_column_is_checked_as_its_new_type(engine):
    """``'1'`` and ``'01'`` differ as text, but the rebuild stores both as ``1``:
    the check must say so before the unique index fails on raw SQL."""
    if await _backend(engine) != "sqlite":
        pytest.skip("PostgreSQL does not turn text into a number by ALTER")
    await _text_qty_rows(engine, "1", "01", "abc", "xyz")

    with pytest.raises(DuplicateDataError) as exc:
        await _sync(engine, _unique_qty(sa.Integer), rebuild=True)
    found = [(d["value"], sorted(d["ids"])) for d in exc.value.duplicates]
    assert found == [(1, ["r0", "r1"])]  # 'abc' and 'xyz' stay text - not both 0
    assert isinstance((await _actual(engine)).columns["qty"], sa.String)


@pytest.mark.asyncio
async def test_a_retype_left_for_migrate_is_checked_as_it_is(engine):
    """The rebuild waits for ``grunt migrate``: the index goes on the text as it
    is now, where ``'1'`` and ``'01'`` are two values."""
    if await _backend(engine) != "sqlite":
        pytest.skip("PostgreSQL alters the type in place")
    await _text_qty_rows(engine, "1", "01")

    await _sync(engine, _unique_qty(sa.Integer))
    assert f"uq_{NAME}_qty" in (await _actual(engine)).unique_indexes


@pytest.mark.asyncio
async def test_a_float_turning_into_an_integer_is_checked_rounded(engine):
    """PostgreSQL's ALTER rounds 1.2 and 0.8 into one 1."""
    if await _backend(engine) != "postgresql":
        pytest.skip("SQLite stores a REAL and an INTEGER alike - no change")
    await _sync(engine, _table(qty_type=sa.Float, unique=False, index=False))
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"INSERT INTO {NAME} (name, qty) VALUES ('a', 1.2), ('b', 0.8)"))

    with pytest.raises(DuplicateDataError) as exc:
        await _sync(engine, _unique_qty(sa.Integer))
    assert exc.value.duplicates[0]["value"] == 1


class _Conn:
    """What ``retyped_sql`` reads of a connection - its SQLAlchemy dialect."""

    def __init__(self, sa_dialect: Any) -> None:
        self.dialect = sa_dialect


def test_retyped_sql_per_backend():
    from sqlalchemy.dialects import mysql, postgresql, sqlite

    from grunt.db.dialects.mysql import MysqlDialect
    from grunt.db.dialects.postgresql import PostgresDialect
    from grunt.db.dialects.sqlite import SqliteDialect

    text_, number = sa.String(140), sa.Integer()
    my, pg, lite = MysqlDialect(), PostgresDialect(), SqliteDialect()
    on_my = _Conn(mysql.dialect())
    rounded = "CAST(ROUND(CAST(qty AS DECIMAL(65, 30))) AS SIGNED)"
    assert my.retyped_sql(on_my, "qty", text_, number) == rounded
    assert my.retyped_sql(on_my, "qty", sa.Float(), number) == rounded
    assert my.retyped_sql(on_my, "qty", text_, sa.String(10)) == "qty"  # no cut
    on_pg = _Conn(postgresql.dialect())
    assert pg.retyped_sql(on_pg, "qty", text_, number) == "qty"
    assert pg.retyped_sql(on_pg, "qty", sa.Float(), number) == "CAST(qty AS INTEGER)"
    on_lite = _Conn(sqlite.dialect())
    assert lite.retyped_sql(on_lite, "qty", number, text_) == "CAST(qty AS TEXT)"
    assert "CAST(qty AS NUMERIC)" in lite.retyped_sql(on_lite, "qty", text_, number)
    assert "THEN CAST(qty AS REAL)" in lite.retyped_sql(on_lite, "qty", text_, sa.Float())


@pytest.mark.asyncio
async def test_text_shortened_below_its_values_is_left_out_not_cut(engine):
    """TEXT -> VARCHAR(5) over values longer than that: the shortening is left
    out (logged) - not cut in the check, where two values sharing their first
    five characters would look like duplicates."""
    await _sync(engine, _table(qty_type=sa.Text, unique=False, index=False))
    async with engine.begin() as conn:
        await conn.execute(
            sa.text(f"INSERT INTO {NAME} (name, qty) VALUES ('a', 'abcde-1'), ('b', 'abcde-2')")
        )

    await _sync(engine, _unique_qty(lambda: sa.String(5)), rebuild=True)
    actual = await _actual(engine)
    assert f"uq_{NAME}_qty" in actual.unique_indexes | actual.uniques
    assert sorted(await _rows(engine, f"SELECT qty FROM {NAME}")) == [("abcde-1",), ("abcde-2",)]


def test_text_to_a_varchar_is_a_reduction():
    from grunt.db.schema.diff import is_varchar_reduction

    assert is_varchar_reduction(sa.String(5), sa.Text())
    assert is_varchar_reduction(sa.String(5), sa.String(10))
    assert not is_varchar_reduction(sa.String(10), sa.String(5))
    assert not is_varchar_reduction(sa.Text(), sa.String(5))
    assert not is_varchar_reduction(sa.String(5), sa.Integer())


@pytest.mark.asyncio
async def test_long_numbers_turning_into_a_float_are_checked_as_doubles(engine):
    """2**53 + 1 and 2**53 are two integers but one double."""
    if await _backend(engine) != "sqlite":
        pytest.skip("PostgreSQL does not turn text into a number by ALTER")
    await _text_qty_rows(engine, "9007199254740993", "9007199254740992")

    with pytest.raises(DuplicateDataError) as exc:
        await _sync(engine, _unique_qty(sa.Float), rebuild=True)
    assert sorted(exc.value.duplicates[0]["ids"]) == ["r0", "r1"]
