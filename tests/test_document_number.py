"""The official number a document gets on registration, without gaps (#358)."""

from datetime import date
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from grunt.document.collection import bulk_delete
from grunt.errors import ApplicationError
from grunt.local import require_engine, system_context
from grunt.naming.numbers import number_key
from grunt.naming.service import naming_service

ERRORS = (ApplicationError, HTTPException)

pytestmark = pytest.mark.asyncio


def _f(fieldname: str, fieldtype: str = "Data", **extra) -> dict:
    return {"fieldname": fieldname, "label": fieldname, "fieldtype": fieldtype, **extra}


FIELDS = [
    _f("title"),
    _f("dept", label="Dept code"),
    _f("no", read_only=True),
    _f("status", "Select", options="Draft\nSigned\nCancelled", default="Draft"),
    _f("signed_on", "Date"),
]
PERMS = [
    {"role": role, "actions": ["read", "write", "create", "delete"]}
    for role in ("System Manager", "Dn Clerk")
]
ON_SIGNED: dict[str, Any] = {
    "number_field": "no",
    "number_pattern": ".###",
    "number_on_state": "Signed",
    "number_date_field": "signed_on",
    "status_field": "status",
}


def _with(**changes: Any) -> dict[str, Any]:
    return ON_SIGNED | changes


async def _save(name: str = "DnPaper", fields: list[dict] | None = None, **extra) -> None:
    from grunt.api.v1.meta import save_doctype

    await save_doctype(
        doctype_data={
            "name": name,
            "label": name,
            "module": "core",
            "fields": fields or FIELDS,
            "permissions": PERMS,
            **extra,
            "__is_new": True,
        }
    )


# Settings


@pytest.mark.parametrize(
    ("period", "prefix", "key"),
    [
        ("Yearly", "", "L.no:2027:"),
        ("Monthly", "", "L.no:2027-01:"),
        ("Never", "A-", "L.no::A-"),
    ],
)
async def test_the_counter_key(period, prefix, key):
    assert number_key("L", "no", period, date(2027, 1, 5), prefix) == key


@pytest.mark.parametrize(
    "wrong",
    [
        {"number_field": "nope"},
        {"number_field": "signed_on"},
        {"number_field": "title"},  # not read-only
        {"number_pattern": "A-"},
        {"number_pattern": ".###./{nope}"},
        {"status_field": None},
        {"number_on_state": "Sent"},
        {"number_date_field": "title"},
        {"fields": [_f("no", read_only=True, required=True), *FIELDS[3:]]},
        {"fields": [_f("no", read_only=True, formula="1"), *FIELDS[3:]]},
        {"fields": [FIELDS[2], FIELDS[3], _f("signed_on", "Date", formula="today")]},
    ],
)
async def test_settings_that_cannot_work_are_refused(ctx, wrong):
    with pytest.raises(HTTPException) as exc:
        await _save(**_with(**wrong))
    assert exc.value.status_code == 422


async def test_the_pattern_may_be_left_to_the_controller(ctx):
    await _save(**_with(number_pattern=None))


async def test_two_first_numbers_at_once(ctx, monkeypatch):
    """Another registration made the counter row after this one looked for it."""
    session = ctx.db._session()
    assert await naming_service.next_counter("Dn:2027:", session) == 1

    execute, missed = session.execute, []

    async def blind_once(stmt, *args, **kwargs):
        if not missed and getattr(stmt, "is_select", False):
            missed.append(stmt)
            stmt = stmt.where(False)
        return await execute(stmt, *args, **kwargs)

    monkeypatch.setattr(session, "execute", blind_once)
    assert await naming_service.next_counter("Dn:2027:", session) == 2
    assert missed


# Registration


class _Clerk:
    """Documents written by an ordinary user."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx

    async def new(self, **data) -> dict:
        return await self.ctx.new_doc("DnPaper", {"title": "t", **data})

    async def save(self, name: str, **data) -> dict:
        return await self.ctx.save_doc("DnPaper", name, data)

    async def sign(self, name: str, **data) -> dict:
        return await self.save(name, status="Signed", **data)


@pytest.fixture
async def clerk(ctx):
    from tests.support import acting_as, make_user

    with acting_as(make_user("clerk@example.com", ["Dn Clerk"])):
        yield _Clerk(ctx)


@pytest.fixture
async def paper(ctx):
    await _save(**ON_SIGNED)


async def _current(ctx, key: str) -> int:
    return await naming_service.current(key, ctx.db._session())


async def test_drafts_take_no_number(ctx, paper, clerk):
    first, gone, second = await clerk.new(), await clerk.new(), await clerk.new()
    assert not first["no"]
    await ctx.delete_doc("DnPaper", gone["name"])
    assert (await clerk.sign(second["name"]))["no"] == "001"
    assert (await clerk.sign(first["name"]))["no"] == "002"
    assert (await ctx.get_doc("DnPaper", first["name"]))["no"] == "002"


async def test_created_already_signed(paper, clerk):
    assert (await clerk.new(status="Signed"))["no"] == "001"


async def test_without_a_status_the_number_comes_on_creation(ctx, clerk):
    async with system_context(ctx.db._session()):
        await _save(**_with(number_on_state=None))
    assert (await clerk.new())["no"] == "001"


async def test_the_date_decides_the_year(ctx, paper, clerk):
    from grunt.utils.dates import local_today

    today = await clerk.sign((await clerk.new())["name"])
    assert str(today["signed_on"])[:10] == local_today().isoformat()
    old = await clerk.sign((await clerk.new())["name"], signed_on="2020-12-30")
    assert str(old["signed_on"])[:10] == "2020-12-30"
    assert old["no"] == "001"
    assert await _current(ctx, "DnPaper.no:2020:") == 1
    assert await _current(ctx, f"DnPaper.no:{local_today().year}:") == 1


async def test_back_to_draft_keeps_the_number(paper, clerk):
    name = (await clerk.new())["name"]
    await clerk.sign(name)
    assert (await clerk.save(name, status="Draft"))["no"] == "001"
    assert (await clerk.sign(name))["no"] == "001"
    assert (await clerk.new(status="Signed"))["no"] == "002"


async def test_a_failed_save_takes_no_number(ctx, paper, clerk, monkeypatch):
    from grunt.document.base import Document

    name = (await clerk.new())["name"]
    session = ctx.db._session()

    async def fail(self) -> None:
        raise RuntimeError("after the number")

    with monkeypatch.context() as patch:
        patch.setattr(Document, "after_save", fail)
        savepoint = await session.begin_nested()
        with pytest.raises(RuntimeError):
            await clerk.sign(name)
        await savepoint.rollback()
    assert (await clerk.sign(name))["no"] == "001"


async def test_an_old_document_is_not_numbered_by_a_save(ctx, paper, clerk):
    from sqlalchemy import update

    name = (await clerk.new())["name"]
    table = (await ctx.get_meta("DnPaper")).table
    await ctx.db._session().execute(
        update(table).where(table.c.name == name).values(status="Signed")
    )
    assert not (await clerk.save(name, title="edited"))["no"]


@pytest.mark.parametrize("value", ["777", None, ""])
async def test_a_given_number_never_changes(ctx, paper, clerk, value):
    name = (await clerk.new(status="Signed"))["name"]
    with pytest.raises(ERRORS):
        await clerk.save(name, no=value)
    assert (await ctx.get_doc("DnPaper", name))["no"] == "001"


async def test_a_number_is_not_typed_in(ctx, paper, clerk):
    draft = await clerk.new(no="777")
    assert not draft["no"]
    with pytest.raises(ERRORS):
        await clerk.save(draft["name"], no="777")


async def test_a_copy_has_no_number(ctx, paper, clerk):
    signed = await clerk.new(status="Signed")
    assert "no" not in await ctx.copy_data("DnPaper", signed["name"])
    copy = await clerk.new(no=signed["no"], status="Draft")
    assert not copy["no"]
    await ctx.delete_doc("DnPaper", copy["name"])


async def test_an_import_brings_its_numbers(ctx, paper):
    async with system_context(ctx.db._session()):
        doc = await ctx.new_doc("DnPaper", {"no": "055", "status": "Signed"})
        assert doc["no"] == "055"
        assert (await ctx.save_doc("DnPaper", doc["name"], {"no": "056"}))["no"] == "056"


async def test_a_field_of_the_pattern_is_needed(ctx, clerk):
    async with system_context(ctx.db._session()):
        await _save(**_with(number_pattern=".###./{dept}"))
    draft = await clerk.new()
    with pytest.raises(ERRORS) as exc:
        await clerk.sign(draft["name"])
    assert "Dept code" in str(getattr(exc.value, "detail", exc.value))
    assert (await clerk.sign(draft["name"], dept="17-07"))["no"] == "001/17-07"


async def test_the_controller_may_choose_the_pattern(paper, clerk, monkeypatch):
    from grunt.document.base import Document

    async def by_year(self, day) -> str:
        return f".###./{day.year}"

    async def no_counter(self, day) -> str:
        return ""

    monkeypatch.setattr(Document, "get_number_pattern", by_year)
    assert (await clerk.new(status="Signed", signed_on="2020-01-01"))["no"] == "001/2020"
    monkeypatch.setattr(Document, "get_number_pattern", no_counter)
    with pytest.raises(ERRORS):
        await clerk.new(status="Signed")


# Deletion


async def test_a_numbered_document_is_not_deleted(ctx, paper, clerk):
    name = (await clerk.new(status="Signed"))["name"]
    other = (await clerk.new())["name"]
    with pytest.raises(ERRORS) as exc:
        await ctx.delete_doc("DnPaper", name)
    assert "001" in str(getattr(exc.value, "detail", exc.value))
    deleted, errors = await bulk_delete(
        ctx.db._session(),
        require_engine(),
        "DnPaper",
        [name],
        "clerk@example.com",
        replace_with=other,
    )
    assert (deleted, len(errors)) == (0, 1)
    assert await ctx.db.exists("DnPaper", name)


async def test_a_cascade_stops_at_a_numbered_document(ctx, paper, clerk):
    async with system_context(ctx.db._session()):
        await _save("DnFolder", [_f("title")])
        await _save(
            "DnLetter",
            [*FIELDS, _f("folder", "Link", options="DnFolder", on_delete="cascade")],
            **ON_SIGNED,
        )
    folder = (await ctx.new_doc("DnFolder", {"title": "f"}))["name"]
    draft = await ctx.new_doc("DnLetter", {"folder": folder})
    await ctx.new_doc("DnLetter", {"folder": folder, "status": "Signed"})
    savepoint = await ctx.db._session().begin_nested()
    with pytest.raises(ERRORS):
        await ctx.delete_doc("DnFolder", folder)
    await savepoint.rollback()  # as the request does
    assert await ctx.db.exists("DnFolder", folder)
    assert await ctx.db.exists("DnLetter", draft["name"])


async def test_bulk_delete_keeps_the_numbered(ctx, paper, clerk):
    draft, signed = await clerk.new(), await clerk.new(status="Signed")
    deleted, errors = await bulk_delete(
        ctx.db._session(),
        require_engine(),
        "DnPaper",
        [draft["name"], signed["name"]],
        "clerk@example.com",
    )
    assert deleted == 1
    assert "001" in str(errors)
    assert not await ctx.db.exists("DnPaper", draft["name"])
    assert await ctx.db.exists("DnPaper", signed["name"])


async def test_the_system_may_delete(ctx, paper):
    doc = await ctx.new_doc("DnPaper", {"status": "Signed"})
    await ctx.delete_doc("DnPaper", doc["name"])
    assert not await ctx.db.exists("DnPaper", doc["name"])


async def test_fast_delete_is_refused(ctx, paper, db_session, monkeypatch):
    from contextlib import asynccontextmanager

    from grunt.auth.doctypes.User.user import SYSTEM_USER
    from grunt.document import bulk_ops

    sent: list[dict] = []

    class Manager:
        async def send_to_user(self, user, message):
            sent.append(message)

    @asynccontextmanager
    async def _session():
        yield db_session

    doc = await ctx.new_doc("DnPaper", {"status": "Signed"})
    await db_session.commit()
    monkeypatch.setattr(bulk_ops, "async_session_factory", _session)
    task = bulk_ops.BulkDeleteTask()
    monkeypatch.setattr(task, "_manager", Manager())
    await task.run_fast_delete_all(
        "DnPaper", filters=None, user=SYSTEM_USER.name, engine=require_engine()
    )
    assert sent[-1]["data"]["deleted"] == 0
    assert "DnPaper" in sent[-1]["data"]["errors"][0]
    assert await ctx.db.exists("DnPaper", doc["name"])


# Found in review


async def test_a_copy_starts_unregistered(ctx, paper, clerk):
    """No workflow here: the status must not register the copy on its first save."""
    signed = await clerk.new(status="Signed", signed_on="2020-12-20")
    data = await ctx.copy_data("DnPaper", signed["name"])
    assert not {"no", "status", "signed_on"} & data.keys()
    copy = await ctx.copy_doc("DnPaper", signed["name"])
    assert not copy["no"]
    await ctx.delete_doc("DnPaper", copy["name"])


async def test_a_registered_date_stays_in_its_period(ctx, paper, clerk):
    name = (await clerk.new(status="Signed", signed_on="2020-12-20"))["name"]
    for day in ("2019-12-20", None):
        with pytest.raises(ERRORS):
            await clerk.save(name, signed_on=day)
    assert str((await clerk.save(name, signed_on="2020-12-21"))["signed_on"])[:10] == "2020-12-21"


async def test_bulk_update_undoes_a_failed_registration(ctx, paper, clerk, monkeypatch):
    from grunt.api.v1.docs.crud import bulk_update
    from grunt.document.base import Document

    bad, good = (await clerk.new(title="bad"))["name"], (await clerk.new())["name"]

    async def fail(self) -> None:
        if self.data.get("title") == "bad":
            raise RuntimeError("after the number")

    monkeypatch.setattr(Document, "after_save", fail)
    result = await bulk_update("DnPaper", [bad, good], "status", "Signed")
    assert (result["updated"], len(result["errors"])) == (1, 1)
    assert (await ctx.get_doc("DnPaper", good))["no"] == "001"
    left = await ctx.get_doc("DnPaper", bad)
    assert (left["no"], left["status"]) == (None, "Draft")


async def test_a_taken_number_is_skipped(ctx, paper, clerk):
    async with system_context(ctx.db._session()):
        for no, day in (("001", "2020-05-01"), ("002", "2020-06-01"), ("003", "2019-06-01")):
            await ctx.new_doc("DnPaper", {"no": no, "status": "Signed", "signed_on": day})
    signed = await clerk.new(status="Signed", signed_on="2020-07-01")
    assert signed["no"] == "003"  # the 003 of 2019 is another count


async def test_an_old_version_is_restored_without_its_number(ctx, clerk):
    from grunt.api.v1.document.history import restore_version
    from grunt.document.versioning import version_service

    async with system_context(ctx.db._session()):
        await _save(**_with(track_changes=True))
    name = (await clerk.new(title="old"))["name"]
    await clerk.save(name, title="new")
    await clerk.sign(name)
    versions = await version_service.get_versions(ctx.db._session(), "DnPaper", name)
    first = min(versions, key=lambda v: v["version"])
    await restore_version(
        "DnPaper", name, str(first["id"] if "id" in first else first["version_id"])
    )
    assert (await ctx.get_doc("DnPaper", name))["no"] == "001"


async def test_a_broken_series_row_is_an_error_not_a_loop(ctx, monkeypatch):
    from sqlalchemy import update

    from grunt.naming import service

    session = ctx.db._session()
    await naming_service.next_counter("DnBroken:", session)
    table = await service._series_table()
    await session.execute(
        update(table).where(table.c.prefix == "DnBroken:").values(prefix="elsewhere")
    )
    with pytest.raises(IntegrityError):
        await naming_service.next_counter("DnBroken:", session)


async def test_raise_counter_never_lowers(ctx):
    session = ctx.db._session()
    for value, current in ((5, 5), (3, 5), (9, 9)):
        await naming_service.raise_counter("DnRaise:", value, session)
        assert await naming_service.current("DnRaise:", session) == current


@pytest.mark.parametrize("value", ["", None])
async def test_an_empty_period_is_yearly(ctx, value):
    await _save(**_with(number_period=value))
    assert (await ctx.get_meta("DnPaper")).number_period == "Yearly"


async def test_a_draft_gets_its_old_date_back(ctx, clerk):
    from grunt.api.v1.document.history import restore_version
    from grunt.document.versioning import version_service

    async with system_context(ctx.db._session()):
        await _save(**_with(track_changes=True))
    name = (await clerk.new(title="a", signed_on="2027-01-01"))["name"]
    await clerk.save(name, title="b")
    await clerk.save(name, signed_on="2027-02-02")
    versions = await version_service.get_versions(ctx.db._session(), "DnPaper", name)
    first = min(versions, key=lambda v: v["version"])
    await restore_version(
        "DnPaper", name, str(first["id"] if "id" in first else first["version_id"])
    )
    assert str((await ctx.get_doc("DnPaper", name))["signed_on"])[:10] == "2027-01-01"


async def test_a_document_signed_while_being_deleted_stays(ctx, paper, clerk, monkeypatch):
    """Another session registers the draft after the delete has read it."""
    from sqlalchemy import update

    from grunt.document import guards
    from grunt.document.mixins import lifecycle
    from grunt.metadata.registry import doctype_registry

    name = (await clerk.new())["name"]
    table = (await doctype_registry.get_meta("DnPaper")).table

    async def sign_meanwhile(*args, **kwargs):
        stmt = update(table).where(table.c.name == name).values(no="001", status="Signed")
        await ctx.db._session().execute(stmt)
        return await guards.check_write(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "check_write", sign_meanwhile)
    with pytest.raises(ERRORS):
        await clerk.ctx.delete_doc("DnPaper", name)
    assert await ctx.db.exists("DnPaper", name)


async def test_raise_counter_when_another_has_just_started_the_series(ctx, monkeypatch):
    session = ctx.db._session()
    look = naming_service._has_series

    async def started_meanwhile(prefix, session_):
        await naming_service.next_counter(prefix, session_)
        return await look(prefix, session_)

    monkeypatch.setattr(naming_service, "_has_series", started_meanwhile)
    await naming_service.raise_counter("DnRace:", 7, session)
    assert await naming_service.current("DnRace:", session) == 7


async def test_the_counter_dialog_gets_the_real_key(ctx):
    from grunt.api.v1.naming import number_series

    await _save(**_with(number_pattern="{dept}-.YYYY.-.###"))
    year = date.today().year
    assert await number_series("DnPaper") == f"DnPaper.no:{year}:{{dept}}-{year}-"
