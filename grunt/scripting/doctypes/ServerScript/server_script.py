"""Controller for the ``ServerScript`` DocType."""

from grunt.document.base import Document


class ServerScript(Document):
    """DocType controller for ServerScript."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    script_type: str  # Type
    ref_doctype: str | None = None  # Document type
    event: str | None = None  # Event
    api_method: str | None = None  # API method
    http_method: str | None = None  # HTTP method
    rate_limit: int | None = None  # Requests per minute
    portal: bool | None = None  # Website users
    cron: str | None = None  # Cron expression
    script: str  # Script (Python)
    is_enabled: bool | None = None  # Active
    is_standard: bool | None = None  # Standard
    app: str | None = None  # App

    # end: auto-generated types
