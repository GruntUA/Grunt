"""ChangeSuggestion - see grunt.integrations.suggestions."""

from datetime import datetime
from typing import Any

from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _


class ChangeSuggestion(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    ref_doctype: str  # Document type
    ref_name: str | None = None  # Document
    kind: str | None = None  # Kind
    fields: str | None = None  # Fields
    source: str  # Source
    source_key: str | None = None  # Key in the source
    status: str | None = None  # Status
    note: str | None = None  # Note
    current_value: Any | None = None  # Current values
    proposed_value: Any | None = None  # Proposed values
    resolved_by: str | None = None  # Resolved by
    resolved_at: datetime | None = None  # Resolved at

    # end: auto-generated types

    async def validate(self) -> None:
        if self.kind == "Update":
            if not self.fields or not self.ref_name:
                throw(_("A suggested update needs the fields and the document"))
        elif self.kind == "Create" and self.ref_name and self.status == "Open":
            throw(_("A suggestion to create a document names no document"))
