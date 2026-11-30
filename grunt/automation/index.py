"""The site's enabled automations, cached per process.

Every document write asks "is there an automation for this DocType and
event?" - the answer must not cost a query. Like
:mod:`grunt.notification.rule_index`: a process-local snapshot per site,
dropped in every process (:mod:`grunt.cache.bus`) when an ``Automation`` is
saved or deleted, with a short TTL as the backstop. The snapshot holds the
rules themselves (there are few) so matching one needs no query either.
"""

import time
from typing import Any

from grunt.cache.bus import fanout
from grunt.db.api import GruntDB
from grunt.local import _session_ctx
from grunt.log import log
from grunt.site.manager import current_site

_db = GruntDB()  # stateless: reads through the context's session

_TTL_SECONDS = 60.0

#: The document events each trigger listens to.
TRIGGER_EVENTS: dict[str, str] = {
    "Created": "after_insert",
    "Saved": "after_save",
    "Updated": "after_update",
    "Field changed": "after_update",
    "Deleted": "after_delete",
    "Workflow transition": "on_transition",
}
EVENTS = frozenset(TRIGGER_EVENTS.values())

# site -> (loaded at, {(doctype, event): [automation rows]})
_snapshots: dict[str, tuple[float, dict[tuple[str, str], list[dict[str, Any]]]]] = {}


@fanout
def invalidate() -> None:
    """Drop the site's snapshot; the next :func:`automations_for` reloads it."""
    _snapshots.pop(current_site.get(), None)


def invalidate_on_change(**_kwargs: object) -> None:
    """Doc-event hook target for ``Automation`` after_save / after_delete."""
    invalidate()


async def _load() -> dict[tuple[str, str], list[dict[str, Any]]] | None:
    if _session_ctx.get() is None:
        return None
    rows = await _db.get_all(
        "Automation",
        filters={"is_enabled": True, "trigger__in": list(TRIGGER_EVENTS)},
        order_by="name",
        order="asc",
        limit=None,
    )
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        if row.ref_doctype:
            key = (str(row.ref_doctype), TRIGGER_EVENTS[str(row.trigger)])
            found.setdefault(key, []).append(dict(row))
    return found


async def automations_for(doctype: str, event: str) -> list[dict[str, Any]]:
    """Enabled automations of *doctype* triggered by *event* (rows without steps)."""
    if event not in EVENTS:
        return []
    site = current_site.get()
    now = time.monotonic()
    hit = _snapshots.get(site)
    if hit is None or now - hit[0] > _TTL_SECONDS:
        try:
            loaded = await _load()
        except Exception:
            # No Automation table yet (before migrate) - nothing to run.
            log.debug("automation.index_load_failed", exc_info=True)
            return []
        if loaded is None:
            return []
        hit = _snapshots[site] = (now, loaded)
    return hit[1].get((doctype, event), [])
