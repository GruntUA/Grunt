"""Did a field change between two versions of a document, and how.

Shared by the "Field changed" trigger of an Automation and the ``value_change``
event of a Notification.
"""

from typing import Any


def same_value(a: Any, b: Any) -> bool:
    """Equal as stored text; ``None`` and ``""`` are the same empty value."""
    return ("" if a is None else str(a)) == ("" if b is None else str(b))


def field_changed(
    before: dict[str, Any] | None,
    doc: dict[str, Any],
    field: str,
    from_value: Any = None,
    to_value: Any = None,
) -> bool:
    """True if *field* differs between *before* and *doc* - and, when given,
    was *from_value* and became *to_value* (empty - any). No *before* (a new
    document) - no change."""
    if before is None or not field:
        return False
    old, new = before.get(field), doc.get(field)
    if same_value(old, new):
        return False
    if from_value not in (None, "") and not same_value(old, from_value):
        return False
    return to_value in (None, "") or same_value(new, to_value)
