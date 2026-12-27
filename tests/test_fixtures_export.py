"""Fixture export (``grunt fixtures export``) and sync-mode loading.

Export turns DB records into portable fixture JSON, a file per record; a
``"sync": true`` file
updates existing records on load, a plain seed file only inserts missing ones.
"""

import json

import pytest

_PARENT = {
    "name": "FxConfig",
    "label": "Fx Config",
    "module": "core",
    "autoname": "field:code",
    "fields": [
        {"fieldname": "code", "label": "Code", "fieldtype": "Data", "required": True},
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {"fieldname": "limit_qty", "label": "Limit", "fieldtype": "Int"},
        {"fieldname": "secret", "label": "Secret", "fieldtype": "Password"},
        {"fieldname": "rows", "label": "Rows", "fieldtype": "Table", "options": "FxConfigRow"},
    ],
}

_CHILD = {
    "name": "FxConfigRow",
    "label": "Fx Config Row",
    "module": "core",
    "is_child": True,
    "fields": [
        {"fieldname": "label", "label": "Label", "fieldtype": "Data"},
        {"fieldname": "amount", "label": "Amount", "fieldtype": "Int"},
    ],
}


@pytest.fixture
async def fx_doctype(ctx):
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**_CHILD, "__is_new": True})
    await save_doctype(doctype_data={**_PARENT, "__is_new": True})
    await ctx.db._session().commit()


async def _make(ctx, code: str = "alpha", **extra):
    doc = await ctx.new_doc(
        "FxConfig",
        {
            "code": code,
            "title": "Alpha",
            "limit_qty": 5,
            "secret": "hunter2",
            "rows": [{"label": "a", "amount": 1}, {"label": "b", "amount": 2}],
            **extra,
        },
    )
    await ctx.db._session().commit()
    return doc


def test_parse_fixture_specs():
    from grunt.fixtures import FixtureSpec, parse_fixture_specs

    specs = parse_fixture_specs(
        ["Role", {"doctype": "Page", "filters": {"name": "x"}, "folder": "01_page"}]
    )
    assert specs == [
        FixtureSpec("Role"),
        FixtureSpec("Page", {"name": "x"}, "01_page"),
    ]
    assert specs[0].folder_name == "role"
    assert FixtureSpec("Email Template").folder_name == "email_template"
    with pytest.raises(ValueError):
        parse_fixture_specs([{"filters": {}}])


@pytest.mark.parametrize(
    "entries",
    [
        [{"doctype": "Role", "file": "00_roles.json"}],  # the old single-file key
        ["Role", {"doctype": "Role", "filters": {"name": "x"}}],  # same default folder
        [{"doctype": "Role", "folder": "x"}, {"doctype": "Page", "folder": "x"}],
        [{"doctype": "Role", "folder": "../roles"}],
        [{"doctype": "Role", "folder": ".."}],
    ],
)
def test_parse_fixture_specs_rejects(entries):
    from grunt.fixtures import parse_fixture_specs

    with pytest.raises(ValueError):
        parse_fixture_specs(entries)


def test_record_filenames_are_unique_and_stable():
    from grunt.fixtures import record_filenames

    names = record_filenames(["Діловод", "Sales Manager", "a-b", "a b"])
    assert names["Діловод"] == "dilovod.json"
    assert names["Sales Manager"] == "sales_manager.json"
    assert names["a-b"] != names["a b"]
    assert names["a-b"].startswith("a_b-")
    # A colliding pair is named the same whatever order it comes in.
    assert record_filenames(["a b", "a-b"])["a b"] == names["a b"]


def test_a_hashed_file_name_never_matches_a_plain_one():
    """``-`` separates the hash; a slug never holds one."""
    from grunt.fixtures import record_filenames

    hashed = record_filenames(["a b", "a-b"])["a b"].removesuffix(".json")
    plain = hashed.replace("-", "_")  # the record that slugs to what the hash looks like
    files = record_filenames(["a b", "a-b", plain])
    assert len(set(files.values())) == 3
    assert files[plain] == f"{plain}.json"


def test_a_long_name_is_cut_and_stays_distinct():
    from grunt.fixtures import record_filenames

    long_a, long_b = "x" * 250 + "a", "x" * 250 + "b"
    files = record_filenames([long_a, long_b])
    assert files[long_a] != files[long_b]
    assert all(len(f.encode()) < 120 for f in files.values())
    assert record_filenames([long_a])[long_a] == files[long_a]  # alone - the same name


@pytest.mark.asyncio
async def test_export_strips_system_and_password_fields(ctx, fx_doctype, tmp_path):
    from grunt.fixtures import FixtureSpec, export_fixtures

    doc = await _make(ctx)
    [(folder, count)] = await export_fixtures([FixtureSpec("FxConfig")], tmp_path)

    assert count == 1
    assert folder == tmp_path / "fx_config"
    data = json.loads((folder / "alpha.json").read_text())
    assert data["doctype"] == "FxConfig"
    assert data["sync"] is True
    [rec] = data["records"]
    assert rec == {
        "name": doc["name"],
        "code": "alpha",
        "title": "Alpha",
        "limit_qty": 5,
        "rows": [
            {"doctype": "FxConfigRow", "label": "a", "amount": 1},
            {"doctype": "FxConfigRow", "label": "b", "amount": 2},
        ],
    }


@pytest.mark.asyncio
async def test_export_writes_a_file_per_record_and_removes_stale(ctx, fx_doctype, tmp_path):
    from grunt.fixtures import FixtureSpec, export_fixtures

    await _make(ctx, "alpha")
    beta = await _make(ctx, "beta")
    spec = FixtureSpec("FxConfig", folder="01_config")
    [(folder, count)] = await export_fixtures([spec], tmp_path)
    assert count == 2
    assert sorted(p.name for p in folder.iterdir()) == ["alpha.json", "beta.json"]

    alpha_mtime = (folder / "alpha.json").stat().st_mtime_ns
    await ctx.delete_doc("FxConfig", beta["name"])
    await ctx.db._session().commit()
    await export_fixtures([spec], tmp_path)

    assert [p.name for p in folder.iterdir()] == ["alpha.json"]
    # An unchanged record's file is not rewritten.
    assert (folder / "alpha.json").stat().st_mtime_ns == alpha_mtime


def test_read_fixture_dir_merges_a_folder(tmp_path):
    from grunt.fixtures import read_fixture_dir

    def put(rel: str, payload) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload) if not isinstance(payload, str) else payload)

    put("00_roles.json", {"doctype": "Role", "records": [{"name": "Seed"}]})
    put("01_config/b.json", {"doctype": "Cfg", "sync": True, "records": [{"name": "b"}]})
    put("01_config/a.json", {"doctype": "Cfg", "sync": True, "records": [{"name": "a"}]})
    put("01_config/broken.json", "{not json")
    put("02_page.json", {"doctype": "Page", "records": [{"name": "home"}]})
    put("03_empty.json", {"doctype": "Page", "records": []})
    put("deep/er/x.json", {"doctype": "Cfg", "records": [{"name": "x"}]})  # not read

    put("04_more_pages.json", {"doctype": "Page", "records": [None, {"name": "about"}]})

    batches = list(read_fixture_dir(tmp_path))
    assert [(b.doctype, b.sync, [r["name"] for r in b.records]) for b in batches] == [
        ("Role", False, ["Seed"]),
        ("Cfg", True, ["a", "b"]),
        ("Page", False, ["home"]),
        # Top-level files are applied one by one - a bad one can't take its
        # neighbour down; a record that is no object is dropped.
        ("Page", False, ["about"]),
    ]
    assert batches[1].label == "01_config/ (2 files)"
    assert batches[2].label == "02_page.json"


@pytest.mark.asyncio
async def test_export_respects_filters(ctx, fx_doctype, tmp_path):
    from grunt.fixtures import FixtureSpec, export_records

    await _make(ctx, "alpha")
    await _make(ctx, "beta")
    records = await export_records(FixtureSpec("FxConfig", {"code": "beta"}))
    assert [r["code"] for r in records] == ["beta"]


@pytest.mark.asyncio
async def test_sync_fixture_updates_existing_record(ctx, fx_doctype, db_session, engine):
    from grunt.fixtures import FixtureSpec, apply_doctype_fixture, export_records

    doc = await _make(ctx)
    [rec] = await export_records(FixtureSpec("FxConfig"))
    rec["title"] = "Changed"
    rec["rows"] = [{"label": "z", "amount": 9}]

    await apply_doctype_fixture("FxConfig", [rec], db_session, engine, sync=True)
    await db_session.commit()

    fresh = await ctx.get_doc("FxConfig", doc["name"])
    assert fresh["title"] == "Changed"
    assert fresh["limit_qty"] == 5
    assert [(r["label"], r["amount"]) for r in fresh["rows"]] == [("z", 9)]


@pytest.mark.asyncio
async def test_seed_fixture_does_not_touch_existing_record(ctx, fx_doctype, db_session, engine):
    from grunt.fixtures import apply_doctype_fixture

    doc = await _make(ctx)
    rec = {"name": doc["name"], "code": "alpha", "title": "Changed"}

    await apply_doctype_fixture("FxConfig", [rec], db_session, engine)
    await db_session.commit()

    assert (await ctx.get_doc("FxConfig", doc["name"]))["title"] == "Alpha"


@pytest.mark.asyncio
async def test_unchanged_sync_fixture_is_not_resaved(ctx, fx_doctype, db_session, engine):
    from grunt.fixtures import FixtureSpec, apply_doctype_fixture, export_records

    doc = await _make(ctx)
    before = (await ctx.get_doc("FxConfig", doc["name"]))["modified_at"]
    records = await export_records(FixtureSpec("FxConfig"))

    await apply_doctype_fixture("FxConfig", records, db_session, engine, sync=True)
    await db_session.commit()

    assert (await ctx.get_doc("FxConfig", doc["name"]))["modified_at"] == before


@pytest.mark.asyncio
async def test_sync_fixture_inserts_missing_record(ctx, fx_doctype, db_session, engine):
    from grunt.fixtures import apply_doctype_fixture

    rec = {"name": "gamma", "code": "gamma", "title": "G", "rows": [{"label": "x", "amount": 3}]}
    await apply_doctype_fixture("FxConfig", [rec], db_session, engine, sync=True)
    await db_session.commit()

    fresh = await ctx.get_doc("FxConfig", "gamma")
    assert fresh["title"] == "G"
    assert [r["label"] for r in fresh["rows"]] == ["x"]


@pytest.mark.asyncio
async def test_sync_fixture_leaves_matching_record_alone(ctx, fx_doctype, db_session, engine):
    """Child rows compare on the fixture's keys - a stored row also holds empty fillers."""
    from grunt.fixtures import apply_doctype_fixture

    doc = await _make(ctx)
    before = (await ctx.get_doc("FxConfig", doc["name"]))["modified_at"]
    rec = {"name": doc["name"], "code": "alpha", "rows": [{"label": "a"}, {"label": "b"}]}

    await apply_doctype_fixture("FxConfig", [rec], db_session, engine, sync=True)
    await db_session.commit()

    assert (await ctx.get_doc("FxConfig", doc["name"]))["modified_at"] == before


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [[], None])
async def test_sync_fixture_with_an_empty_table_settles(ctx, fx_doctype, db_session, engine, empty):
    """An empty child table in the fixture clears the stored rows once; a record
    without rows is not saved again on every migrate."""
    from grunt.fixtures import apply_doctype_fixture

    doc = await _make(ctx)
    rec = {"name": doc["name"], "code": "alpha", "rows": empty}

    await apply_doctype_fixture("FxConfig", [rec], db_session, engine, sync=True)
    await db_session.commit()
    cleared = await ctx.get_doc("FxConfig", doc["name"])
    assert not cleared["rows"]

    await apply_doctype_fixture("FxConfig", [rec], db_session, engine, sync=True)
    await db_session.commit()
    assert (await ctx.get_doc("FxConfig", doc["name"]))["modified_at"] == cleared["modified_at"]
