"""Migration 0031 (#357): users named by an email get a stable id, and every
place that holds a user follows - on the site's real tables."""

import importlib
from itertools import count
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from grunt.auth.user_id_migration import (
    _merge,
    migrate_user_ids,
    places_of,
    summary,
)
from grunt.metadata.compiler import MULTI_LINK_TABLE
from grunt.metadata.doctype import DocType
from grunt.metadata.registry import doctype_registry

migration: Any = importlib.import_module("grunt.db.migrations.versions.0031_stable_user_ids")

ALICE = "alice@example.com"
BOB_ID = "b0b0b0b0b0"  # already migrated: id name, address in email
BOB = "bob@example.com"
GONE = "gone@example.com"

TASK = {
    "name": "UidTask",
    "label": "Uid Task",
    "module": "core",
    "track_seen": True,
    "fields": [
        {"fieldname": "title", "label": "Title", "fieldtype": "Data"},
        {"fieldname": "assignee", "label": "Assignee", "fieldtype": "Link", "options": "User"},
        {"fieldname": "watchers", "label": "Watchers", "fieldtype": "MultiLink", "options": "User"},
        {"fieldname": "ref_doctype", "label": "Ref", "fieldtype": "Link", "options": "DocType"},
        {
            "fieldname": "ref_name",
            "label": "Ref",
            "fieldtype": "DynamicLink",
            "options": "ref_doctype",
        },
        {"fieldname": "data", "label": "Data", "fieldtype": "JSON"},
        {"fieldname": "condition", "label": "Condition", "fieldtype": "Code"},
    ],
}


def _ids():
    n = count(1)
    return lambda: f"id{next(n):08d}"


async def _table(doctype: str) -> sa.Table:
    meta = await doctype_registry.get_meta(doctype)
    assert meta is not None
    return meta.table


async def _run(db_session, **kwargs):
    conn = await db_session.connection()
    return await conn.run_sync(lambda c: migrate_user_ids(c, make_id=_ids(), **kwargs))


async def _row(db_session, doctype: str, name: str) -> dict:
    t = await _table(doctype)
    return dict((await db_session.execute(sa.select(t).where(t.c.name == name))).mappings().one())


@pytest.fixture
async def site(ctx, db_session):
    """A site as #357 found it: users named by their address, everything
    holding those names."""
    from grunt.api.v1.meta import save_doctype

    await save_doctype(doctype_data={**TASK, "__is_new": True})
    for name, email in ((ALICE, ALICE), (BOB_ID, BOB)):
        await ctx.new_doc(
            "User", {"name": name, "email": email, "first_name": "F", "last_name": "L"}
        )
    task = (await ctx.new_doc("UidTask", {"title": "t"}))["name"]
    other = (await ctx.new_doc("UidTask", {"title": "sync"}))["name"]
    about_alice = (await ctx.new_doc("UidTask", {"title": "about"}))["name"]

    tasks = await _table("UidTask")
    await db_session.execute(
        sa.update(tasks)
        .where(tasks.c.name == task)
        .values(
            owner=ALICE,
            modified_by="system@grunt.local",
            assignee=BOB,
            data={"filters": [["owner", "=", ALICE]], ALICE: {"by": BOB}, "n": 1},
            condition=f"doc.owner == '{ALICE}' or user == 'nobody@example.com'",
            _seen=[ALICE, BOB_ID],
        )
    )
    await db_session.execute(
        sa.update(tasks)
        .where(tasks.c.name == other)
        .values(owner="Crystal Finance sync", modified_by="Some Name", assignee=GONE)
    )
    await db_session.execute(
        sa.update(tasks)
        .where(tasks.c.name == about_alice)
        .values(ref_doctype="User", ref_name=ALICE)
    )
    await db_session.execute(
        sa.insert(MULTI_LINK_TABLE).values(
            parent_doctype="UidTask",
            parent_name=task,
            parent_field="watchers",
            idx=0,
            link_doctype="User",
            link_name=ALICE,
        )
    )
    roles = await _table("UserRole")
    await db_session.execute(
        sa.insert(roles).values(
            name="ur-alice",
            owner="system",
            parent_name=ALICE,
            parent_doctype="User",
            parent_field="roles",
            role_name="All",
        )
    )
    versions = await _table("DocVersion")
    for name, ref, doc, changes in (
        ("v-task", "UidTask", task, {"owner": [None, ALICE]}),
        ("v-user", "User", ALICE, {"email": [None, ALICE]}),
    ):
        await db_session.execute(
            sa.insert(versions).values(
                name=name,
                owner=ALICE,
                ref_doctype=ref,
                doc_id=doc,
                version=1,
                user=ALICE,
                changes=changes,
            )
        )
    sessions = await _table("UserSession")
    await db_session.execute(
        sa.insert(sessions).values(name="s-alice", owner=ALICE, user=ALICE, is_active=True)
    )
    await db_session.commit()
    return {"task": task, "other": other, "about": about_alice}


@pytest.mark.asyncio
async def test_rewrites_every_place(site, db_session):
    report = await _run(db_session)
    await db_session.commit()

    alice = report.renamed[ALICE]
    gone = report.archived[GONE]
    assert alice != gone and BOB_ID not in report.renamed

    user = await _row(db_session, "User", alice)
    assert user["email"] == ALICE
    archived = await _row(db_session, "User", gone)
    assert (archived["email"], archived["full_name"], bool(archived["is_active"])) == (
        GONE,
        GONE,
        False,
    )

    task = await _row(db_session, "UidTask", site["task"])
    assert (task["owner"], task["modified_by"], task["assignee"]) == (alice, "system", BOB_ID)
    assert task["data"] == {"filters": [["owner", "=", alice]], alice: {"by": BOB_ID}, "n": 1}
    assert task["_seen"] == [alice, BOB_ID]
    assert ALICE in task["condition"]  # code is reported, not rewritten
    assert [(lit.doctype, lit.value) for lit in report.literals] == [("UidTask", ALICE)]

    other = await _row(db_session, "UidTask", site["other"])
    assert (other["owner"], other["modified_by"], other["assignee"]) == (
        "system",
        "Some Name",
        gone,
    )
    assert report.leftovers == {("UidTask", "modified_by"): ["Some Name"]}

    about = await _row(db_session, "UidTask", site["about"])
    assert about["ref_name"] == alice

    ml = MULTI_LINK_TABLE
    assert (await db_session.scalar(sa.select(ml.c.link_name))) == alice
    assert (await _row(db_session, "UserRole", "ur-alice"))["parent_name"] == alice

    v_task = await _row(db_session, "DocVersion", "v-task")
    assert (v_task["user"], v_task["owner"], v_task["changes"]) == (
        alice,
        alice,
        {"owner": [None, alice]},
    )
    v_user = await _row(db_session, "DocVersion", "v-user")
    assert (v_user["doc_id"], v_user["user"]) == (alice, alice)
    assert v_user["changes"] == {"email": [None, ALICE]}  # an address of the User itself

    session = await _row(db_session, "UserSession", "s-alice")
    assert (session["user"], bool(session["is_active"])) == (alice, False)
    assert report.sessions_closed == 1


@pytest.mark.asyncio
async def test_second_run_finds_nothing(site, db_session):
    await _run(db_session)
    await db_session.commit()

    again = await _run(db_session)
    assert again.done
    assert again.changes == [] and again.sessions_closed == 0
    assert again.leftovers == {("UidTask", "modified_by"): ["Some Name"]}


@pytest.mark.asyncio
async def test_dry_run_counts_and_writes_nothing(site, db_session):
    dry = await _run(db_session, dry_run=True)
    await db_session.commit()

    assert (await _row(db_session, "UidTask", site["task"]))["owner"] == ALICE
    users = await _table("User")
    assert await db_session.scalar(sa.select(users.c.name).where(users.c.email == GONE)) is None
    assert bool((await _row(db_session, "UserSession", "s-alice"))["is_active"])

    real = await _run(db_session)
    assert dry.dry_run and not real.dry_run
    assert set(dry.renamed) == set(real.renamed) and set(dry.archived) == set(real.archived)
    assert sorted(dry.changes, key=str) == sorted(real.changes, key=str)
    assert dry.leftovers == real.leftovers and dry.literals == real.literals
    assert dry.sessions_closed == real.sessions_closed == 1
    assert any("would be" in line for line in summary(dry))


@pytest.mark.asyncio
async def test_orphans_kept(site, db_session):
    report = await _run(db_session, orphans="keep")
    await db_session.commit()

    assert report.archived == {}
    assert (await _row(db_session, "UidTask", site["other"]))["assignee"] == GONE
    assert report.leftovers[("UidTask", "assignee")] == [GONE]


@pytest.mark.asyncio
async def test_the_alembic_revision_runs_it(site, db_session):
    conn = await db_session.connection()

    def upgrade(c):
        migration.op = Operations(MigrationContext.configure(c))
        migration.upgrade()

    await conn.run_sync(upgrade)
    await db_session.commit()
    users = await _table("User")
    names = set(await db_session.scalars(sa.select(users.c.name)))
    assert not any("@" in n for n in names)


def test_no_user_table_is_fine():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        report = migrate_user_ids(conn)
    assert report.done


def test_the_bundled_core_json_wins_over_a_stale_definition():
    """Alembic runs before the DocType sync: a field the core JSON already made
    a Link to User is still a Data field in the stored definition."""
    data = {
        "name": "ViewLog",
        "label": "View Log",
        "module": "activity",
        "fields": [{"fieldname": "viewed_by", "label": "By", "fieldtype": "Data"}],
    }
    stored = DocType.model_validate(
        {**data, "fields": [*data["fields"], {"fieldname": "x", "label": "X", "fieldtype": "Data"}]}
    )
    bundled = DocType.model_validate(
        {**data, "fields": [{**data["fields"][0], "fieldtype": "Link", "options": "User"}]}
    )
    merged = _merge(stored, bundled)
    assert [f.fieldname for f in merged.fields] == ["viewed_by", "x"]
    places = places_of(merged, {"name", "owner", "modified_by", "viewed_by", "x"})
    assert places.columns == ["owner", "modified_by", "viewed_by"]


@pytest.mark.asyncio
async def test_an_address_in_other_case_is_that_user(site, db_session):
    tasks = await _table("UidTask")
    await db_session.execute(
        sa.update(tasks).where(tasks.c.name == site["other"]).values(assignee=ALICE.upper())
    )
    await db_session.commit()

    report = await _run(db_session)
    await db_session.commit()
    assert ALICE.upper() not in report.archived
    other = await _row(db_session, "UidTask", site["other"])
    assert other["assignee"] == report.renamed[ALICE]


@pytest.mark.asyncio
async def test_a_stored_builtin_address_does_not_take_the_builtins_writes(site, ctx, db_session):
    await ctx.new_doc(
        "User",
        {
            "name": "system@grunt.local",
            "email": "system@grunt.local",
            "first_name": "S",
            "last_name": "L",
        },
    )
    await db_session.commit()

    report = await _run(db_session)
    await db_session.commit()
    assert report.renamed["system@grunt.local"] not in ("system", "system@grunt.local")
    assert (await _row(db_session, "UidTask", site["task"]))["modified_by"] == "system"


@pytest.mark.asyncio
async def test_spellings_of_one_lost_address_share_one_archived_user(site, db_session):
    tasks = await _table("UidTask")
    await db_session.execute(
        sa.update(tasks).where(tasks.c.name == site["about"]).values(owner=GONE.upper())
    )
    await db_session.commit()

    report = await _run(db_session)
    await db_session.commit()
    assert len(report.archived) == 1
    about = await _row(db_session, "UidTask", site["about"])
    other = await _row(db_session, "UidTask", site["other"])
    assert about["owner"] == other["assignee"]
    assert (await _row(db_session, "User", about["owner"]))["email"] == GONE


@pytest.mark.asyncio
async def test_a_multilink_to_no_user_is_a_leftover(site, db_session):
    await db_session.execute(
        sa.insert(MULTI_LINK_TABLE).values(
            parent_doctype="UidTask",
            parent_name=site["other"],
            parent_field="watchers",
            idx=0,
            link_doctype="User",
            link_name="Some Name",
        )
    )
    await db_session.commit()

    report = await _run(db_session)
    assert report.leftovers[("MultiLink", "link_name")] == ["Some Name"]
