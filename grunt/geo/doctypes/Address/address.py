"""Controller for the ``Address`` DocType - a postal address, linked to any
number of documents (:mod:`grunt.contacts.links`)."""

from grunt.contacts.doctypes.LinkedDocument.linked_document import LinkedDocument
from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
lazy from grunt.contacts.links import fill_primary, sync_primary
lazy from grunt.geo.address_format import address_lines


class Address(Document):
    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    address_type: str | None = None  # Address type
    country: str  # Country
    region: str | None = None  # Region / Oblast
    city: str | None = None  # City (directory)
    city_text: str | None = None  # City (text)
    zip_code: str | None = None  # Postal code
    street: str | None = None  # Street
    building: str | None = None  # Building
    apartment: str | None = None  # Apartment / Office
    full_address: str | None = None  # Full address
    notes: str | None = None  # Notes
    links: list[LinkedDocument] = []  # Linked documents

    # end: auto-generated types

    async def validate(self) -> None:
        if not self.city and not self.city_text:
            throw(_("A city is required: pick one from the list or type it in"))
        await fill_primary(self)

    async def on_load(self) -> None:
        # In the reader's language: directory names have a Ukrainian title.
        self.full_address = await self._build_full_address()

    async def before_save(self) -> None:
        self.full_address = await self._build_full_address()

    async def after_save(self) -> None:
        await sync_primary(self)

    async def _build_full_address(self) -> str:
        """One line - the country's address template, lines joined by commas."""
        return ", ".join(await address_lines(self))
