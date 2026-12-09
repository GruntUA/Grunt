"""Maintenance mode and announcements for Desk: the status every user reads,
the administrator's switch, and the notice to connected clients.

The CLI (``grunt maintenance``, ``grunt update``) changes the flag file from
another process, which has no WebSocket: every web process looks at the flag
every few seconds (:func:`watch_maintenance`) and tells its clients to read
the status again when it changed.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

from grunt.api.context import whitelist
from grunt.auth.current import acting_user
from grunt.log import log
from grunt.publish import broadcast
from grunt.site import maintenance
from grunt.site.doctypes.SystemAnnouncement.system_announcement import active_announcements
from grunt.site.manager import current_site, site_manager

#: The event that tells clients to read :func:`get_status` again.
EVENT = "maintenance"


@whitelist(method="GET")
async def get_status() -> dict[str, Any]:
    """Maintenance mode of this site and the announcements shown now."""
    state = maintenance.get(current_site.get()) if current_site.get() else None
    return {
        "active": state is not None,
        "message": state.message if state else "",
        "enabled_at": state.enabled_at or None if state else None,
        "source": state.source if state else None,
        # With the upcoming ones: Desk shows each on time by itself.
        "announcements": await active_announcements(datetime.now(UTC), upcoming=True),
    }


@whitelist(method="POST", perm="grunt.manage_maintenance")
async def set_mode(active: bool, message: str = "") -> dict[str, Any]:
    """Turn maintenance mode on (with *message*) or off - writes the flag file."""
    site = current_site.get()
    if active:
        user = acting_user()
        by = user.email or user.name or "desk"
        maintenance.enable(site, message.strip(), source="manual", by=by)
    else:
        maintenance.disable(site)
    await broadcast(event=EVENT, data={})
    return await get_status()


async def watch_maintenance(interval: float = 3.0) -> None:
    """Every *interval* seconds: tell clients of each site whose mode changed."""
    seen: dict[str, Any] = {site: maintenance.get(site) for site in site_manager.get_sites()}
    while True:
        await asyncio.sleep(interval)
        for site in site_manager.get_sites():
            state = maintenance.get(site)
            if state == seen.get(site):
                continue
            seen[site] = state
            log.info("maintenance.changed", site=site, active=state is not None)
            try:
                await broadcast(event=EVENT, data={})
            except Exception as e:  # noqa: BLE001 - the next change notifies again
                log.warning("maintenance.notify_failed", site=site, error=str(e))


__all__ = ["EVENT", "get_status", "set_mode", "watch_maintenance"]
