# Outgoing webhooks

An **Outgoing Webhook** sends an HTTP request to another system when a
document of one DocType is created, changed, deleted, submitted or cancelled.
It needs no code: create an `OutgoingWebhook` record in Desk.

| Field | Meaning |
|-------|---------|
| Document type + Event | What triggers it: `after_insert`, `after_update`, `after_delete`, `on_submit`, `on_cancel`. `notification` means the webhook is only posted to by notification rules (see [Notifications](notifications.md)) |
| Webhook URL | A Jinja template: `https://crm.example/orders/{{ doc.name }}`. Every value it prints is URL-encoded, so a value can't add a path or a query of its own |
| Method | `POST` (default), `PUT`, `PATCH` or `DELETE` |
| Body | **Document** (the default) or **Template** |
| Fields | With *Document*: send only these fields (plus `name`). Empty sends all of them |
| Body template + Content type | With *Template*: your own body and its `Content-Type` (default `application/json`) |
| Secret (HMAC) | Signs the body: `X-Grunt-Signature: sha256=<hex>` |
| Headers (JSON) | Extra headers, e.g. `{"Authorization": "Bearer …"}` |
| Condition (Python) | Send only when it is true: `doc.get('status') == 'Open'` |
| Timeout (sec) | How long to wait for the answer (default 10) |

## The body

*Document* sends:

```json
{"event": "after_insert", "doctype": "ToDo", "doc": {"name": "…", "description": "…"}, "timestamp": 1764496800}
```

Values in `doc` are strings (or `null`).

*Template* renders the body with `doc`, `event`, `doctype` and `timestamp`.
For JSON, pass values through `tojson`, which also quotes and escapes strings:

```jinja
{"text": {{ ("New task: " ~ doc.description) | tojson }}, "due": {{ doc.date | tojson }}}
```

With `application/json`, a body that doesn't parse as JSON is not sent. The
webhook's log records the error instead. For a form, set the content type to
`application/x-www-form-urlencoded` and write
`text={{ doc.description | urlencode }}`.

A notification webhook (event `notification`) always sends the notification's
own JSON. Its URL is taken as is, with no template.

## Delivery

The method, URL and body are built when the event happens, from the document
as it is then. The request goes out after the transaction commits, through
the outbox, so a save doesn't wait for the remote server and a rollback sends
nothing. A failed delivery (no answer, or a non-2xx status) is retried with a
growing backoff, up to 8 attempts. Every attempt is written to
**WebhookLog**, and the form's *Delivery log* shows the latest ones.

*Test* on the form sends the latest document of the type, or a stand-in
document when there is none yet. The test skips the condition.
