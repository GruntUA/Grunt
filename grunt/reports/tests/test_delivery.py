"""Scheduled report delivery: due-date rules and the queued XLSX email."""

import io
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from grunt.reports.delivery import (
    is_due,
    last_slot,
    parse_recipients,
    retry_after,
    send_report_now,
)

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 9, 23, 9, 30, tzinfo=KYIV)  # a Wednesday, 09:30 site time
SEVEN = time(7, 0)


def _kyiv(d: date, hour: int = 7, minute: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=KYIV)


@pytest.mark.parametrize(
    ("frequency", "at", "weekday", "day", "slot"),
    [
        (None, SEVEN, None, None, None),
        ("", SEVEN, None, None, None),
        ("Daily", SEVEN, None, None, _kyiv(date(2026, 9, 23))),
        ("Daily", time(10, 0), None, None, _kyiv(date(2026, 9, 22), 10)),
        ("Daily", time(9, 30), None, None, _kyiv(date(2026, 9, 23), 9, 30)),
        ("Weekly", SEVEN, "Wednesday", None, _kyiv(date(2026, 9, 23))),
        ("Weekly", time(12, 0), "Wednesday", None, _kyiv(date(2026, 9, 16), 12)),
        ("Weekly", SEVEN, "Monday", None, _kyiv(date(2026, 9, 21))),
        ("Weekly", SEVEN, "Friday", None, _kyiv(date(2026, 9, 18))),
        ("Weekly", SEVEN, None, None, _kyiv(date(2026, 9, 21))),  # Monday by default
        ("Monthly", SEVEN, None, 23, _kyiv(date(2026, 9, 23))),
        ("Monthly", SEVEN, None, 25, _kyiv(date(2026, 8, 25))),
        ("Monthly", SEVEN, None, None, _kyiv(date(2026, 9, 1))),  # the 1st by default
        ("Monthly", SEVEN, None, 31, _kyiv(date(2026, 8, 31))),
    ],
)
def test_last_slot(frequency, at, weekday, day, slot):
    assert last_slot(frequency, at, weekday, day, NOW) == slot


def test_last_slot_short_month_takes_its_last_day():
    march = datetime(2026, 3, 2, 8, 0, tzinfo=KYIV)
    assert last_slot("Monthly", SEVEN, None, 31, march) == _kyiv(date(2026, 2, 28))
    assert last_slot("Monthly", SEVEN, None, 30, datetime(2026, 2, 28, 8, tzinfo=KYIV)) == _kyiv(
        date(2026, 2, 28)
    )


def test_last_slot_on_a_time_skipped_by_daylight_saving():
    """03:30 doesn't exist in Kyiv on 2026-03-29 (03:00 -> 04:00): at 04:00 it is
    01:00 UTC and the slot - 03:30 at the old offset, 01:30 UTC - is still ahead."""
    at = time(3, 30)
    before = datetime(2026, 3, 29, 4, 0, tzinfo=KYIV)
    assert last_slot("Daily", at, None, None, before) == _kyiv(date(2026, 3, 28), 3, 30)
    after = datetime(2026, 3, 29, 4, 30, tzinfo=KYIV)
    assert last_slot("Daily", at, None, None, after) == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    # Sent at 04:00 for yesterday's slot - not due again until the new one.
    sent = _report(schedule_time="03:30:00", last_sent_at=before)
    assert is_due(sent, datetime(2026, 3, 29, 4, 15, tzinfo=KYIV)) is False


def _report(**values):
    return {"schedule_frequency": "Daily", "created_at": datetime(2026, 1, 1, tzinfo=UTC), **values}


def test_is_due_after_the_send_time_until_sent():
    assert is_due(_report(), NOW) is True
    assert is_due(_report(last_sent_at=_kyiv(date(2026, 9, 22))), NOW) is True
    assert is_due(_report(last_sent_at=_kyiv(date(2026, 9, 23), 7, 1)), NOW) is False


def test_is_due_waits_for_the_send_time():
    sent_yesterday = _kyiv(date(2026, 9, 22), 10)
    assert is_due(_report(schedule_time="10:00:00", last_sent_at=sent_yesterday), NOW) is False
    later = datetime(2026, 9, 23, 10, 0, tzinfo=KYIV)
    assert is_due(_report(schedule_time="10:00:00", last_sent_at=sent_yesterday), later) is True


def test_is_due_catches_up_a_missed_slot():
    """The server was down on Monday 07:00 - the weekly report goes out on its next run."""
    report = _report(
        schedule_frequency="Weekly",
        schedule_weekday="Monday",
        last_sent_at=_kyiv(date(2026, 9, 14)),
    )
    assert is_due(report, NOW) is True


def test_is_due_new_report_waits_for_its_first_slot():
    """A report scheduled after today's send time doesn't go out at once."""
    created = datetime(2026, 9, 23, 8, 0, tzinfo=KYIV)
    assert is_due(_report(created_at=created), NOW) is False
    assert is_due(_report(created_at=created), datetime(2026, 9, 24, 7, 0, tzinfo=KYIV)) is True


def test_is_due_accepts_iso_strings_and_utc():
    assert is_due(_report(last_sent_at="2026-09-22T07:00:00Z"), NOW) is True
    # 04:30 UTC is 07:30 in Kyiv - after today's slot.
    assert is_due(_report(last_sent_at="2026-09-23T04:30:00+00:00"), NOW) is False
    assert is_due(_report(schedule_frequency=None), NOW) is False


def test_retry_after_doubles_up_to_six_hours():
    assert retry_after(0) == timedelta(0)
    assert retry_after(1) == timedelta(minutes=5)
    assert retry_after(2) == timedelta(minutes=10)
    assert retry_after(4) == timedelta(minutes=40)
    assert retry_after(8) == timedelta(hours=6)
    assert retry_after(10_000) == timedelta(hours=6)


def test_is_due_waits_after_a_failed_send():
    failed = _report(schedule_failures=2, schedule_failed_at=NOW - timedelta(minutes=9))
    assert is_due(failed, NOW) is False
    assert is_due(failed, NOW + timedelta(minutes=1)) is True


def test_parse_recipients():
    assert parse_recipients("a@x.ua, b@x.ua;\n c@x.ua\n\n") == ["a@x.ua", "b@x.ua", "c@x.ua"]
    assert parse_recipients(None) == []


def test_attachment_encoding_round_trip():
    from grunt.email.service import decode_attachments, encode_attachments

    stored = encode_attachments([{"filename": "r.xlsx", "mimetype": "x/y", "content": b"\x00\x01"}])
    assert decode_attachments(stored) == [
        {"filename": "r.xlsx", "mimetype": "x/y", "content": b"\x00\x01"}
    ]
    assert encode_attachments(None) is None
    assert decode_attachments(None) == []


@pytest.mark.asyncio
async def test_send_report_queues_xlsx_and_stamps_last_sent(ctx):
    import openpyxl

    from grunt.email.service import decode_attachments

    doc = await ctx.new_doc(
        "Report",
        {
            "report_name": "Daily Answer",
            "report_type": "Query",
            "query": "SELECT 42 AS answer",
            "schedule_frequency": "Daily",
            "schedule_recipients": "boss@grunt.example.com, ops@grunt.example.com",
        },
    )
    await ctx.db._session().commit()

    assert await send_report_now(doc["name"]) == 2
    await ctx.db._session().commit()

    queued = await ctx.db.get_all(
        "EmailQueue",
        filters={"subject__like": "Звіт «Daily Answer»"},
        fields=["recipient", "attachments"],
        limit=None,
    )
    assert sorted(q["recipient"] for q in queued) == [
        "boss@grunt.example.com",
        "ops@grunt.example.com",
    ]
    [att] = decode_attachments(queued[0]["attachments"])
    assert att["filename"] == "Daily Answer.xlsx"
    sheet = openpyxl.load_workbook(io.BytesIO(att["content"])).active
    assert sheet is not None
    assert [c.value for c in sheet[1]] == ["answer"]
    assert sheet["A2"].value == 42

    report = await ctx.get_doc("Report", doc["name"])
    assert report["last_sent_at"]


@pytest.fixture
def run_scheduled(monkeypatch):
    """Run ``send_scheduled_reports`` on the test database."""
    import conftest as _cf
    from grunt.reports import delivery

    monkeypatch.setattr(delivery.site_manager, "get_active_site", lambda: "test", raising=False)
    monkeypatch.setattr(
        delivery.site_manager, "get_session_maker", lambda _s: _cf.TestSessionLocal, raising=False
    )
    monkeypatch.setattr(
        delivery.site_manager, "get_engine", lambda _s: _cf.test_engine, raising=False
    )
    return delivery.send_scheduled_reports


async def _scheduled(ctx, name: str) -> str:
    doc = await ctx.new_doc(
        "Report",
        {
            "report_name": name,
            "report_type": "Query",
            "query": "SELECT 1 AS one",
            "schedule_frequency": "Daily",
            "schedule_time": "00:00:00",
            "schedule_recipients": "boss@grunt.example.com",
        },
    )
    # Created long ago, so today's slot is due.
    await ctx.db.set_value("Report", doc["name"], "created_at", datetime(2026, 1, 1, tzinfo=UTC))
    await ctx.db._session().commit()
    return doc["name"]


async def _queued(ctx, name: str) -> int:
    return len(
        await ctx.db.get_all(
            "EmailQueue", filters={"subject__like": f"%{name}%"}, fields=["name"], limit=None
        )
    )


@pytest.mark.asyncio
async def test_scheduled_send_skips_a_slot_claimed_by_another_run(ctx, run_scheduled):
    from grunt.claims import claim
    from grunt.reports.delivery import due_slot
    from grunt.site.settings import site_now

    name = await _scheduled(ctx, "Claimed Report")
    report = (await ctx.db.get_all("Report", filters={"name": name}, fields=["*"], limit=1))[0]
    slot = due_slot(report, await site_now())
    assert slot is not None
    # An overlapping run holds the slot.
    assert await claim(f"report:{name}:{slot.isoformat()}")
    await ctx.db._session().commit()

    await run_scheduled()
    assert await _queued(ctx, "Claimed Report") == 0


@pytest.mark.asyncio
async def test_scheduled_send_counts_a_failure_and_waits(ctx, run_scheduled, monkeypatch):
    from grunt.reports import delivery

    name = await _scheduled(ctx, "Failing Report")

    async def broken(*_args, **_kwargs):
        raise RuntimeError("the report broke")

    monkeypatch.setattr(delivery, "send_report", broken)
    await run_scheduled()
    report = await ctx.db.get_value(
        "Report",
        name,
        ["schedule_failures", "schedule_failed_at", "last_sent_at"],
        as_dict=True,
    )
    assert report["schedule_failures"] == 1
    assert report["schedule_failed_at"]
    assert not report["last_sent_at"]

    await run_scheduled()  # within the wait - not tried again
    assert (await ctx.db.get_value("Report", name, "schedule_failures")) == 1


@pytest.mark.asyncio
async def test_scheduled_send_after_failures_resets_them(ctx, run_scheduled):
    name = await _scheduled(ctx, "Recovered Report")
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    await ctx.db.set_value(
        "Report", name, {"schedule_failures": 3, "schedule_failed_at": an_hour_ago}
    )
    await ctx.db._session().commit()

    await run_scheduled()
    report = await ctx.db.get_value(
        "Report",
        name,
        ["schedule_failures", "schedule_failed_at", "last_sent_at"],
        as_dict=True,
    )
    assert report["last_sent_at"]
    assert not report["schedule_failures"]
    assert not report["schedule_failed_at"]
    assert await _queued(ctx, "Recovered Report") == 1
