"""Controller for the ``Contact`` DocType - a person reached by email or phone,
linked to any number of documents (:mod:`grunt.contacts.links`)."""

from typing import Any

from grunt.contacts.doctypes.ContactEmail.contact_email import ContactEmail
from grunt.contacts.doctypes.ContactPhone.contact_phone import ContactPhone
from grunt.contacts.doctypes.LinkedDocument.linked_document import LinkedDocument
from grunt.document.base import Document
lazy from grunt.contacts.links import fill_primary, sync_primary


class Contact(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    last_name: str | None = None  # Last name
    first_name: str  # First name
    middle_name: str | None = None  # Middle name
    position: str | None = None  # Position
    organization: str | None = None  # Organization
    full_name: str | None = None  # Full name
    email: str | None = None  # Primary email
    phone: str | None = None  # Primary phone
    notes: str | None = None  # Notes
    email_ids: list[ContactEmail] = []  # Emails
    phone_nos: list[ContactPhone] = []  # Phones
    links: list[LinkedDocument] = []  # Linked documents

    # end: auto-generated types

    async def validate(self) -> None:
        self.full_name = " ".join(
            p.strip()
            for p in (self.last_name, self.first_name, self.middle_name)
            if p and p.strip()
        )
        self.email = _single_primary(self.email_ids, "email")
        self.phone = _single_primary(self.phone_nos, "phone")
        await fill_primary(self)

    async def after_save(self) -> None:
        await sync_primary(self)


def _single_primary(rows: list[Any] | None, value_field: str) -> str | None:
    """Leave exactly one primary row (the first marked, else the first) and
    return its value - the denormalised field on the Contact itself."""
    rows = [r for r in rows or [] if getattr(r, value_field, None)]
    if not rows:
        return None
    chosen = next((r for r in rows if r.is_primary), rows[0])
    for r in rows:
        r.is_primary = r is chosen
    return str(getattr(chosen, value_field)).strip()
