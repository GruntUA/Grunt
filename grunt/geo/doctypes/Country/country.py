"""Controller for the ``Country`` DocType."""

from grunt.document.base import Document
from grunt.errors import throw
from grunt.i18n import _
lazy from grunt.geo.address_format import check_template


class Country(Document):
    """DocType controller for Country."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    code: str  # ISO 3166-1 alpha-2 code
    code3: str | None = None  # ISO 3166-1 alpha-3 code
    numeric_code: str | None = None  # Numeric code
    flag_emoji: str | None = None  # Flag
    title: str  # Name (English)
    title_uk: str | None = None  # Name (Ukrainian)
    continent: str | None = None  # Continent
    capital: str | None = None  # Capital
    phone_code: str | None = None  # Dialing code
    tld: str | None = None  # Top-level domain
    currency: str | None = None  # Currency
    official_language: str | None = None  # Official language
    is_active: bool | None = None  # Active
    address_template: str | None = None  # Address template

    # end: auto-generated types

    async def validate(self) -> None:
        if self.address_template and (error := check_template(self.address_template)):
            throw(_("Address template: %(error)s") % {"error": error})
