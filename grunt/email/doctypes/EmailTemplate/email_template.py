"""Controller for the ``EmailTemplate`` DocType - one default per document type."""

from grunt.db.api import GruntDB
from grunt.document.base import Document

_db = GruntDB()  # stateless: reads through the context's session


class EmailTemplate(Document):
    """DocType controller for EmailTemplate."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    label: str  # Name
    is_active: bool | None = None  # Active
    reference_doctype: str | None = None  # Document type
    is_default: bool | None = None  # Default
    subject: str  # Email subject
    body: str  # Text (plain)
    body_html: str | None = None  # Text (HTML)
    is_standard: bool | None = None  # Standard
    app: str | None = None  # App
    description: str | None = None  # Where used / available fields

    # end: auto-generated types

    async def validate(self) -> None:
        if not self.is_active:
            self.is_default = False

    async def after_save(self) -> None:
        if not self.is_default:
            return
        # A new default for the document type (or for every form, when it has
        # none) clears the old one.
        scope = (
            {"reference_doctype": self.reference_doctype}
            if self.reference_doctype
            else {"reference_doctype__is": "not set"}
        )
        await _db.bulk_update(
            "EmailTemplate",
            {"is_default": True, "name__ne": self.id, **scope},
            {"is_default": False},
        )
