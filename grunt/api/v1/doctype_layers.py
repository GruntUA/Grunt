"""What the site changed in a DocType, writing it to the app's files and
dropping it (:mod:`grunt.metadata.local_changes`)."""

import json
from typing import Any

from grunt.api.context import whitelist
from grunt.i18n import _
from grunt.local import require_session
from grunt.metadata import local_changes
from grunt.metadata.layers import Change

_SHOWN = 80


@whitelist(method="GET", perm="grunt.manage_doctypes")
async def get_changes(doctype: str) -> dict[str, Any]:
    """The site's changes of *doctype*: ``{app, is_new, conflicts, changes}``.
    ``is_new`` - it is in no app's files; ``conflict`` of a change - the app
    changed the same thing; ``unsure`` - maybe an old difference nobody made;
    ``chosen`` - written when no paths are given."""
    found = await local_changes.local_changes(require_session(), doctype)
    return {
        "app": found.app,
        "is_new": found.is_new,
        "conflicts": found.conflicts,
        "changes": [
            {
                "path": c.path,
                "kind": c.kind,
                "label": _label(c),
                "before": shown(c.before),
                "after": shown(c.after),
                "conflict": c.path in found.conflicts,
                "unsure": c.path in found.unsure,
                "chosen": c.path in found.by_default,
            }
            for c in found.changes
        ],
    }


@whitelist(method="POST", perm="grunt.manage_doctypes")
async def write_to_app(doctype: str, paths: list[str] | None = None) -> dict[str, Any]:
    """Write the changes *paths* (the ``chosen`` ones when not given) to the app's files."""
    return {"path": await local_changes.write_to_app(require_session(), doctype, paths)}


@whitelist(method="POST", perm="grunt.manage_doctypes")
async def discard(doctype: str) -> dict[str, Any]:
    """Put back the app's definition; returns :func:`get_changes`."""
    await local_changes.discard(require_session(), doctype)
    return await get_changes(doctype)


def _label(change: Change) -> str:
    """What changed, for a person: ``Field phone``, ``Field title: label``."""
    prop, _dot, rest = change.path.partition(".")
    if not rest:
        names = {
            "permissions": _("Permissions"),
            "field_order": _("Field order"),
            "action_order": _("Action order"),
        }
        return names.get(prop, prop)
    name, attr = rest, ""
    if change.kind == "changed":
        name, _dot, attr = rest.rpartition(".")
    what = _("Field") if prop == "fields" else _("Action")
    return f"{what} {name}: {attr}" if attr else f"{what} {name}"


def shown(value: Any) -> str:
    """*value* as a short text."""
    if value in (None, "", [], {}):
        return ""
    if isinstance(value, dict) and (label := value.get("label") or value.get("fieldname")):
        text = str(label)
    elif isinstance(value, str):
        text = " ".join(value.split())
    else:
        text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= _SHOWN else text[: _SHOWN - 1] + "…"
