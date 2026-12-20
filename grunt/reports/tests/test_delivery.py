"""Scheduled report delivery: due-date rules and the queued XLSX email."""

import io
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from grunt.reports.delivery import is_due, last_slot, parse_recipients, send_report_now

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
