"""What an ``OutgoingWebhook`` sends for one event: method, URL, body.

Built when the event happens - from the document as it was then - and queued
with the delivery (:func:`grunt.webhook.service.deliver_webhook`).

* The URL is a Jinja template (``https://crm.example/orders/{{ doc.name }}``):
  every value it prints is percent-encoded, so a value can't add a path or a
  query of its own.
* The body is either the document envelope (``event``, ``doctype``, ``doc``,
  ``timestamp``; ``doc`` cut down to the webhook's ``payload_fields``) or the webhook's
  own Jinja template, sent with its ``content_type``.

Templates are written in the desk, so they render in a sandbox.
"""

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from jinja2 import TemplateError
lazy from jinja2.sandbox import SandboxedEnvironment

from grunt.utils.undefined import RowUndefined

METHODS = ("POST", "PUT", "PATCH", "DELETE")
BODY_DOCUMENT = "Document"
BODY_TEMPLATE = "Template"
JSON = "application/json"


class WebhookTemplateError(Exception):
    """A template that doesn't render (or a JSON body that isn't JSON)."""


@dataclass
class Request:
    method: str
    url: str
    body: str
    content_type: str


def _dumps(value: Any, **kwargs: Any) -> str:
    # Dates, decimals... as text - `{{ doc.due_date | tojson }}` must not fail.
    return json.dumps(value, ensure_ascii=False, default=str, **kwargs)


_envs: dict[str, SandboxedEnvironment] = {}


def _env(kind: str) -> SandboxedEnvironment:
    if kind not in _envs:
        env = SandboxedEnvironment(
            autoescape=False,
            enable_async=True,
            undefined=RowUndefined,
            # An empty field prints nothing, not "None"; in a URL every printed
            # value is one percent-encoded segment.
            finalize=(
                (lambda v: "" if v is None else quote(str(v), safe=""))
                if kind == "url"
                else (lambda v: "" if v is None else v)
            ),
        )
        env.policies["json.dumps_function"] = _dumps
        _envs[kind] = env
    return _envs[kind]


def is_template(text: str | None) -> bool:
    return bool(text) and ("{{" in text or "{%" in text)  # type: ignore[operator]


def syntax_error(template: str | None, kind: str = "body") -> str | None:
    """The syntax error in *template*, or None."""
    try:
        _env(kind).parse(template or "")
    except TemplateError as exc:
        return str(exc)
    return None


async def _render(template: str, kind: str, context: dict[str, Any]) -> str:
    if not is_template(template):
        return template
    try:
        return await _env(kind).from_string(template).render_async(**context)
    except Exception as exc:
        # Anything the template's own code raises (TemplateError, 1 / 0, a bad
        # filter argument…) - a desk-written template must never fail the
        # document write that fired the webhook.
        raise WebhookTemplateError(f"{kind}: {exc}") from exc


def field_list(fields: str | list[str] | None) -> list[str]:
    if isinstance(fields, str):  # a MultiSelect may come stored as text
        fields = fields.replace(",", "\n").splitlines()
    return [f.strip() for f in fields or [] if f.strip()]


async def build(
    wh: Any, event: str, doctype: str, doc: dict[str, Any], *, is_test: bool = False
) -> Request:
    """The request *wh* (an ``OutgoingWebhook``) sends for *event* on *doc*."""
    timestamp = int(time.time())
    context = {"doc": doc, "event": event, "doctype": doctype, "timestamp": timestamp}
    url = await _render(str(wh.url or ""), "url", context)
    method = str(wh.get("request_method") or "POST").upper()
    if wh.get("body_type") == BODY_TEMPLATE:
        content_type = str(wh.get("content_type") or JSON).strip()
        body = await _render(str(wh.get("body_template") or ""), "body", context)
        if content_type.split(";")[0].strip().lower() == JSON:
            try:
                json.loads(body)
            except ValueError as exc:
                raise WebhookTemplateError(f"body is not JSON: {exc}") from exc
        return Request(method, url, body, content_type)

    fields = field_list(wh.get("payload_fields"))
    if fields:
        doc = {k: doc.get(k) for k in ["name", *fields] if k in doc}
    envelope: dict[str, Any] = {
        "event": event,
        "doctype": doctype,
        "doc": {k: str(v) if v is not None else None for k, v in doc.items()},
        "timestamp": timestamp,
    }
    if is_test:
        envelope["is_test"] = True
    return Request(method, url, _dumps(envelope), JSON)


__all__ = [
    "BODY_DOCUMENT",
    "BODY_TEMPLATE",
    "METHODS",
    "Request",
    "WebhookTemplateError",
    "build",
    "field_list",
    "is_template",
    "syntax_error",
]
