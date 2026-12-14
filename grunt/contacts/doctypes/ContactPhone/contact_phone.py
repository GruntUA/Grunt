"""Controller for the ``ContactPhone`` DocType - one phone of a Contact."""

from grunt.document.base import Document


class ContactPhone(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    phone: str  # Phone
    kind: str | None = None  # Type
    is_primary: bool | None = None  # Primary

    # end: auto-generated types
