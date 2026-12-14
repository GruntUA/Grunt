"""Controller for the ``LinkedDocument`` DocType - one link of a record to a
document (:mod:`grunt.contacts.links`)."""

from grunt.document.base import Document


class LinkedDocument(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    link_doctype: str  # Document type
    link_name: str  # Document
    is_primary: bool | None = None  # Primary

    # end: auto-generated types
