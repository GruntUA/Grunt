"""Controller for the ``SystemAnnouncement`` DocType - the Desk banners.

Every Desk user reads the active ones through
``grunt.site.maintenance_api.get_status`` (no permission on the DocType
needed); a change signals connected clients to look again.
"""

from datetime import UTC, datetime
from typing import Any

from grunt.db.api import GruntDB
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.publish import broadcast

#: The event that tells clients to fetch the announcements again.
EVENT = "system_announcements"

_LEVEL_ORDER = {"Critical": 0, "Warning": 1, "Info": 2}
_db = GruntDB()


class SystemAnnouncement(Document):
    """A banner at the top of Desk, within its period."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    message: str  # Message
    level: str | None = None  # Level
    enabled: bool | None = None  # Enabled
    dismissible: bool | None = None  # Can be dismissed
    show_from: datetime | None = None  # Show from
    show_until: datetime | None = None  # Show until

    # end: auto-generated types

    async def validate(self) -> None:
        start, end = _aware(self.show_from), _aware(self.show_until)
        if start and end and end <= start:
            throw(_("Show until must be later than show from"), "VALIDATION_ERROR")

    async def after_save(self) -> None:
        await broadcast(event=EVENT, data={})

    async def after_delete(self) -> None:
        await broadcast(event=EVENT, data={})


def _aware(value: Any) -> datetime | None:
    """A stored datetime (or its ISO string) as aware UTC."""
    if not value:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _iso(value: Any) -> str | None:
    aware = _aware(value)
    return aware.isoformat() if aware else None


async def active_announcements(now: datetime, *, upcoming: bool = False) -> list[dict[str, Any]]:
    """The enabled announcements whose period holds *now* - Critical first,
    the most recently changed first within a level. Read without permission
    checks: every Desk user sees them.

    *upcoming* - also those that start later: an open Desk page shows them on
    time by itself (it checks the period against its own clock).
    """
    rows = await _db.get_all(
        "SystemAnnouncement",
        filters={"enabled": 1},
        fields=[
            "name",
            "message",
            "level",
            "dismissible",
            "show_from",
            "show_until",
            "modified_at",
        ],
        order_by="modified_at",
        order="desc",
        limit=None,
    )
    now = _aware(now) or now
    active = []
    for row in rows:
        start, end = _aware(row["show_from"]), _aware(row["show_until"])
        if (start and start > now and not upcoming) or (end and end < now):
            continue
        active.append(
            {
                "name": row["name"],
                "message": row["message"],
                "level": row["level"] or "Info",
                "dismissible": row["dismissible"] is not False and row["dismissible"] != 0,
                "show_from": _iso(row["show_from"]),
                "show_until": _iso(row["show_until"]),
                "modified": _iso(row["modified_at"]),
            }
        )
    active.sort(key=lambda a: _LEVEL_ORDER.get(a["level"], 3))  # stable: modified desc within
    return active
