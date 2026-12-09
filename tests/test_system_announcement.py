"""SystemAnnouncement: the Desk banners - which are shown now, and the signal
that tells clients to look again."""

from datetime import UTC, datetime, timedelta

import pytest

from grunt.errors import APIError
from grunt.site.doctypes.SystemAnnouncement import system_announcement as sa

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


@pytest.fixture
def broadcasts(monkeypatch):
    sent = []

    async def broadcast(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(sa, "broadcast", broadcast)
    return sent


async def _new(ctx, message, **values):
    return await ctx.new_doc("SystemAnnouncement", {"message": message, **values})


async def test_active_window_filters(ctx, broadcasts):
    await _new(ctx, "always")
    await _new(ctx, "past", show_from=NOW - 3 * HOUR, show_until=NOW - HOUR)
    await _new(ctx, "now", show_from=NOW - HOUR, show_until=NOW + HOUR)
    await _new(ctx, "future", show_from=NOW + HOUR)
    await _new(ctx, "open end", show_from=NOW - HOUR)

    shown = {a["message"] for a in await sa.active_announcements(NOW)}

    assert shown == {"always", "now", "open end"}


async def test_disabled_hidden(ctx, broadcasts):
    await _new(ctx, "off", enabled=False)
    await _new(ctx, "on")

    assert [a["message"] for a in await sa.active_announcements(NOW)] == ["on"]


async def test_critical_first_and_fields(ctx, broadcasts):
    await _new(ctx, "info", level="Info")
    await _new(ctx, "critical", level="Critical", dismissible=False)
    await _new(ctx, "warning", level="Warning")

    rows = await sa.active_announcements(NOW)

    assert [a["message"] for a in rows] == ["critical", "warning", "info"]
    assert set(rows[0]) == {
        "name",
        "message",
        "level",
        "dismissible",
        "show_from",
        "show_until",
        "modified",
    }
    assert rows[0]["dismissible"] is False
    assert rows[1]["dismissible"] is True  # the default


async def test_until_before_from_rejected(ctx, broadcasts):
    with pytest.raises(APIError):
        await _new(ctx, "bad", show_from=NOW, show_until=NOW - HOUR)


async def test_save_and_delete_broadcast(ctx, broadcasts):
    doc = await _new(ctx, "hello")
    assert [b["event"] for b in broadcasts] == ["system_announcements"]

    await ctx.delete_doc("SystemAnnouncement", doc["name"])
    assert [b["event"] for b in broadcasts] == ["system_announcements"] * 2


async def test_upcoming_included_on_request(ctx, broadcasts):
    """Open Desk pages get a future announcement in advance; the browser shows it on time."""
    await _new(ctx, "future", show_from=NOW + HOUR)
    await _new(ctx, "past", show_until=NOW - HOUR)

    assert await sa.active_announcements(NOW) == []
    upcoming = await sa.active_announcements(NOW, upcoming=True)
    assert [a["message"] for a in upcoming] == ["future"]
