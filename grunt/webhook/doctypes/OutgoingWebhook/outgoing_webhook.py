"""Controller for the ``OutgoingWebhook`` DocType."""

from grunt.document.base import SYS_FIELDS, Document
from grunt.errors import throw
from grunt.i18n import _
from grunt.metadata.registry import doctype_registry
from grunt.webhook.request import BODY_TEMPLATE, field_list, is_template, syntax_error


class OutgoingWebhook(Document):
    """DocType controller for OutgoingWebhook."""

    # begin: auto-generated types
    # This code is auto-generated. Do not modify anything in this block.

    doctype_name: str | None = None  # Document type
    event: str  # Event
    url: str  # Webhook URL
    request_method: str | None = None  # Method
    body_type: str | None = None  # Body
    payload_fields: list[str] | None = None  # Fields
    body_template: str | None = None  # Body template (Jinja)
    content_type: str | None = None  # Content type
    secret: str | None = None  # Secret (HMAC)
    headers: str | None = None  # Headers (JSON)
    condition: str | None = None  # Condition (Python)
    timeout: int | None = None  # Timeout (sec)
    is_enabled: bool | None = None  # Active

    # end: auto-generated types

    async def validate(self) -> None:
        # The document type matters to document events; a webhook only notification
        # rules post to ("notification") has none.
        if self.event != "notification" and not self.doctype_name:
            throw(_("Choose the document type"), "VALIDATION_ERROR")
        self.request_method = (self.request_method or "POST").upper()
        if self.event == "notification":
            # A notification rule posts its own body, with no document to fill a template.
            if is_template(self.url):
                throw(_("A notification webhook takes a plain URL"), "VALIDATION_ERROR")
            return
        if error := syntax_error(self.url, "url"):
            throw(_("URL template: %(error)s") % {"error": error}, "VALIDATION_ERROR")
        if self.body_type == BODY_TEMPLATE:
            if not (self.body_template or "").strip():
                throw(_("Write the body template"), "VALIDATION_ERROR")
            if error := syntax_error(self.body_template):
                throw(_("Body template: %(error)s") % {"error": error}, "VALIDATION_ERROR")
        elif self.payload_fields and self.doctype_name:
            meta = await doctype_registry.get_or_none(self.doctype_name)
            known = {f.fieldname for f in meta.fields} | SYS_FIELDS if meta else set()
            wanted = field_list(self.payload_fields)
            if meta and (unknown := [f for f in wanted if f not in known]):
                throw(
                    _("%(doctype)s has no fields: %(fields)s")
                    % {"doctype": self.doctype_name, "fields": ", ".join(unknown)},
                    "VALIDATION_ERROR",
                )
