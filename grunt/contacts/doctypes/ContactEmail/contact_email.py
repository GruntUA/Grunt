"""Controller for the ``ContactEmail`` DocType - one email of a Contact."""

from grunt.document.base import Document


class ContactEmail(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    email: str  # Email
    is_primary: bool | None = None  # Primary

    # end: auto-generated types
