# The `grunt` API

The `grunt` package is the primary API for app developers. It is available in:

- Controller methods (`validate`, `before_save`, `after_insert`, etc.)
- Hook functions (`@on("after_insert", ...)`)
- Server Scripts (available as `grunt` global)

```python
import grunt
```

One namespace: translation and logging (`from grunt import _, log`), request helpers
(`grunt.whitelist`, `grunt.throw`, `grunt.get_user`, `grunt.get_session`,
`grunt.log_error`) and the document API below (bound from the internal `GruntApp`
singleton). Rarely used plumbing (`set_user`, `clear_context`, `queue_email`, …)
is imported from its own module.

`grunt.get_user()` never invents a user: outside a request or
`grunt.context(...)` / `grunt.system_context(...)` it raises a 401.

---

## Document CRUD

### Reading by the controller class - `Invoice.get_doc` / `find_doc` / `get_list`

Every controller reads its own documents - typed, so the IDE knows the fields of
what comes back. Each checks the user's `read` permission, hides the fields they
may not see and fires the read hooks (`before_read`, `after_read`):

```python
invoice = await Invoice.get_doc("INV-0001")  # Invoice; 404 if missing
invoice = await Invoice.find_doc("INV-0001")  # Invoice | None
invoices = await Invoice.get_list(  # list[Invoice]
    filters={"status": "Open", "amount__gte": 1000},
    fields=["name", "customer", "amount"],
    order_by="created_at desc",
    limit=50,
)
invoices[0].customer
new = await Invoice.create(customer="CUST-1", amount=100)  # saved
```

`get_list` gives the values as stored (a datetime stays a datetime). A row of a
list holds only the fields asked for and no child tables: reading a field it
lacks raises `AttributeError`, and `save()` refuses it - read the document with
`get_doc` to change it. A field hidden from the reader reads as `None`.
`ignore_permissions=True` reads as the system (see below).

The `grunt.*` functions below take the DocType **name** and return `AttrDict`
rows - for code that only learns the DocType at run time (reports, imports,
generic tools).

### `grunt.get_doc(doctype, id_or_name)`

Fetch a single document by id or name, as an `AttrDict`.

Enforces `read` permission and triggers read hooks (`before_read`, `after_read`).

```python
invoice = await grunt.get_doc("Invoice", "INV-0001")
print(invoice.amount)
```

### `grunt.find_doc(doctype, id_or_name)`

Same as `get_doc`, but returns `None` instead of raising a 404 when the
document doesn't exist. Use this whenever "not found" is an expected outcome
you're about to branch on, not an error to propagate:

```python
existing = await grunt.find_doc("Customer", {"email": email})
if existing is None:
    ...
```

### `grunt.new_doc(doctype, data)`

Create a new document and return it (runs all lifecycle hooks).

```python
order = await grunt.new_doc(
    "Order",
    {
        "customer": "CUST-001",
        "status": "Draft",
        "amount": 1500.0,
    },
)
```

### `grunt.save_doc(doctype, id_or_name, data)`

Update an existing document (partial update — omitted fields unchanged).

```python
await grunt.save_doc("Order", order["id"], {"status": "Confirmed"})
```

### `grunt.delete_doc(doctype, id_or_name)`

Delete a document (runs `before_delete` / `after_delete` hooks).

### `grunt.bulk_delete_docs(doctype, ids, *, replace_with=None)`

Delete several documents in one transaction. Each one goes through the same checks and hooks as `delete_doc`: permissions (a `match` too), the workflow, write guards, `before_delete` / `after_delete`. Only the writes are batched. A document a check refuses stays and is reported; its partial changes are rolled back. A failing `after_delete` hook fails the whole batch, as it fails a single delete. Returns `(deleted_count, errors)`, with errors as `"<id>: <message>"`.

`after_delete` handlers get `bulk=True`: the search entries and the activity log are already written for the whole batch, so a handler can skip work it would batch itself.

### `grunt.copy_doc(doctype, id_or_name, *, overrides)` / `grunt.copy_data(doctype, id_or_name)`

`copy_data` returns the values a copy starts with, and `copy_doc` inserts that copy with `overrides` applied. A copy leaves out:

- the standard columns (`name`, `owner`, `created_at`, `modified_at`, `modified_by`);
- fields marked `no_copy`, in child-table rows too;
- the workflow state and the fields its states set, so the copy starts in the initial state.

The form's **Duplicate** fills a new form from the same data, through the RPC `grunt.api.v1.document.meta.get_copy`.

```python
draft = await grunt.copy_doc("Invoice", original_id, overrides={"status": "Draft"})
```

### `grunt.get_list(doctype, *, filters, fields, limit, page, order_by, order, search)`

Fetch a page of documents shaped for the API (the list view, REST): `AttrDict`
rows with datetimes as ISO strings and Link titles added. Returns a
`DocumentList` - a list with the pagination in `.meta` (`to_dict()` gives
`{"data": ..., "meta": ...}`); `search` and `cursor` page like the list view.

Enforces `read` permission and triggers read hooks (`before_read`, `after_read`).
In application code with a known DocType read with `Order.get_list(...)` instead.

```python
open_orders = await grunt.get_list(
    "Order",
    filters={"status": "Open", "amount__gte": "1000"},
    fields=["name", "customer", "amount"],
    limit=50,
    order_by="created_at",
    order="desc",
)
open_orders.meta["total"]
```

`order_by` is one field, optionally with its direction: `"created_at"`,
`"created_at asc"`, `"created_at desc"` (a direction in the string wins over
`order`). An unknown field, several fields (`"a, b"`) or another word than
`asc`/`desc` is a 422 - the list is never quietly sorted by something else.
The same holds for `grunt.db.get_all` and the REST list (`sort_by` / `sort_order`).

Filters are as strict: a filter on a field the DocType doesn't have (a typo, a
renamed field, a virtual `read_formula` field) or with an operator its field
doesn't take is a 422 - it is never dropped, which would return the rows it
meant to leave out. A List report is the one exception: a filter on a field the
viewer may not see (field-level permissions, a Link target they can't read) is
skipped, so a shared report still runs for them and tells nothing about it.

The DocType form's **Playground** tab (Studio) runs a list request with
filters; it also creates a document from the DocType's form and shows the JSON
the API returns and the REST calls with `curl` - then rolls everything back.

### `grunt.count(doctype, *, filters)`

Count documents matching filters.

```python
total = await grunt.count("Order", filters={"status": "Open"})
```

### `grunt.aggregate(doctype, *, filters, group_by, aggregations, order_by, order, limit)`

GROUP BY over the rows the current user may read: read permission, row-level
`match` rules and shares apply, and permission-hidden fields cannot be used.
`group_by` takes fieldnames or a period: `day(f)`, `month(f)`, `quarter(f)`,
`year(f)` (labels `2026-09-23`, `2026-09`, `2026-Q3`, `2026`). Without
`aggregations`, each group gets a `count`.

```python
rows = await grunt.aggregate(
    "Invoice",
    filters={"status": "Paid"},
    group_by="month(posting_date)",
    aggregations={"total": "sum(amount)", "n": "count()"},
    order_by="month(posting_date)",
    order="asc",
)
# [{"month(posting_date)": "2026-09", "total": 4200.0, "n": 7}, ...]
```

`grunt.db.aggregate` takes the same arguments without any permission checks.

### `grunt.bulk_insert(doctype, records)`

Create multiple documents in a single DB round-trip (no hooks).

```python
ids = await grunt.bulk_insert(
    "LogEntry",
    [
        {"level": "info", "message": "Started"},
        {"level": "info", "message": "Done"},
    ],
)
```

### `grunt.bulk_update(doctype, filters, values)`

Update multiple documents matching filters in a single query (no hooks).

```python
count = await grunt.bulk_update(
    "Order",
    filters={"status": "Draft"},
    values={"status": "Cancelled"},
)
```

---

## Database helpers (`grunt.db`)

### `grunt.db.get_value(doctype, filters, fieldname)`

Return a single field value from the first matching document.

Low-level direct DB access: no permission checks and no lifecycle/read hooks.

```python
name = await grunt.db.get_value("Customer", {"email": "a@b.com"}, "full_name")
```

### `grunt.db.set_value(doctype, doc_id, fieldname, value)`

Update a single field on a document.

Low-level direct DB access: no permission checks and no lifecycle/read hooks.

```python
await grunt.db.set_value("Invoice", invoice_id, "status", "Paid")
```

### `grunt.db.exists(doctype, filters)`

Return the document `name` if a match exists, else `None`.

Low-level direct DB access: no permission checks and no lifecycle/read hooks.

```python
if await grunt.db.exists("Customer", {"email": "a@b.com"}):
    grunt.throw("Customer already registered")
```

### `grunt.db.get_all(doctype, *, filters, fields, limit, order_by, order)`

Fetch a list of rows (lower-level than `get_list`): by controller class rows of
that class, as `get_list` gives them; by DocType name `AttrDict` rows.

```python
for order in await grunt.db.get_all(Order, filters={"status": "Open"}, fields=["name", "amount"]):
    total += order.amount
```

Low-level direct DB access: no permission checks and no lifecycle/read hooks.
`grunt.db.get_doc(Order, name)` and `grunt.db.get_value(Order, name, [...], as_dict=True)`
take the class the same way (a bare row - no child tables).

---

## REST API standard — two transports, not one

The HTTP surface has exactly two sanctioned shapes. Every new endpoint must be
one or the other — never a bespoke third pattern.

**1. REST `/api/v1/docs/{doctype}(/{id})`** — the 5 base CRUD verbs, and
*nothing else*:

```
GET    /api/v1/docs/{doctype}             list
GET    /api/v1/docs/{doctype}/{id}        get one
POST   /api/v1/docs/{doctype}             create
PUT    /api/v1/docs/{doctype}/{id}        update
DELETE /api/v1/docs/{doctype}/{id}        delete → 204 No Content, empty body
```

Implemented once, generically, in `grunt/api/v1/docs/crud.py` — it already
works for any registered DocType, no per-doctype code needed.

**2. RPC `/api/v1/method/{dotted.path}`** — everything else: any action that
isn't one of the 5 verbs above, any sub-resource of a document (comments,
bookmarks, versions, tree structure, workflow transitions, link-field search,
export/print, bulk operations, cross-doctype search, reports...), and any
operation that doesn't map to a single resource at all. See "Whitelisted
methods" below — the dotted path is the Python import path to the function
(or `module.Class.method` for a class method/staticmethod — the dispatcher
supports both).

Do **not** invent action verbs in a `/docs/{doctype}/...` path
(`/docs/{doctype}/some-action`) — that used to happen (`link_search`,
`bulk-delete`, `tree/move/{id}`...) and it's why this rule exists now. If an
operation isn't pure CRUD on one document, it's a whitelisted method, full
stop. Each method declares its own HTTP verb (`GET`, `POST`, `PUT` or
`DELETE`) — see "Choosing the verb" below.

Generic (any-doctype) document operations that aren't tied to one specific
DocType's own controller are whitelisted functions in `grunt.api.v1.document`
(one module per area: `tree`, `links`, `export`, `history`, `collaboration`,
`workflow`, `meta`) — `grunt.api.v1.document.tree.get_tree`,
`grunt.api.v1.document.links.link_search`,
`grunt.api.v1.document.export.print`, etc. The `Document` class carries no HTTP
methods: the document layer stays free of the services these operations use. An
operation specific to one DocType (e.g. running a saved `Report`) belongs in
*that* DocType's own controller file instead —
`grunt.reports.doctypes.Report.report.run`, following the same pattern as
`grunt.activity.doctypes.ActivityLog.activity_log.list_activity`.

Name the function for what it does, without repeating context its module
already supplies, but not so bare it becomes ambiguous: `tree.get_tree` /
`tree.move_tree_node`, `links.link_search`, `workflow.apply_workflow_transition`
(not `apply_transition`). Drop a qualifier only when nothing is lost by dropping
it — `history.get_versions` / `get_activity_log` / `get_timeline`,
`collaboration.get_comments` / `add_comment`, `meta.get_backlinks`.

### List/query parameter conventions (REST list endpoints)

- **Pagination**: `page` (1-based) + `per_page` — never `limit`/`page_length`.
- **Filtering**: `filter[field__op]=value` / `fast_filter[field__op]=value`
  (`fast_filter` is lower precedence, `filter` overrides it for the same
  key) — parsed by `grunt.api.v1.docs.utils.parse_query_filters`. RPC methods
  take the equivalent as one `filters: dict[str, Any] | None` kwarg (a JSON
  object) instead of bracket-style query keys — Python identifiers can't
  contain `[`/`]`, and the method dispatcher already JSON-decodes any
  query/body value that looks like an object.
- **Search**: `search` (never `q`).
- **Sort**: `sort_by` + `sort_order`, the latter always constrained to
  `^(asc|desc)$`.

### Response envelope

Every JSON response — success or error — uses the helpers in
`grunt/api/v1/schemas/response.py`:

```python
from grunt.api.v1.schemas.response import ok, ok_list

return ok(doc)  # {"success": true, "data": doc}
return ok_list(items, total=n, page=p, per_page=pp)  # + "meta": {...}
return ok(message="Done")  # {"success": true, "message": "Done"}
```

Errors go through `grunt.errors.error_body`/`APIError` —
`{"success": false, "error": {"code", "message", "details"}}`. Never return a
bare Pydantic model or a hand-built dict — both `/api/v1/docs/*` and
`/api/v1/method/*` follow this envelope contract (for method calls the wrapper
is applied by the dispatcher), no exceptions. The dispatcher
already does this wrapping automatically for whitelisted methods (`return`
the raw value, not `ok(...)`) — see below.

The one deliberate exception: binary/streaming responses (CSV/XLSX export,
PDF/HTML print) return a raw `Response`/`StreamingResponse`, unwrapped — the
method dispatcher forwards any `Response` instance verbatim instead of
JSON-wrapping it.

---

## Whitelisted methods (`@grunt.whitelist`)

Any module-level `async def` becomes a callable HTTP RPC endpoint
(`/api/v1/method/<dotted.path>`) when decorated:

```python
@grunt.whitelist(method="GET")
async def order_total(order_id: str) -> float:
    order = await grunt.get_doc("Order", order_id)
    return order.grand_total


@grunt.whitelist(method="POST")
async def approve_order(order_id: str) -> dict:
    return await grunt.save_doc("Order", order_id, {"status": "Approved"})
```

- `method=` — required: the HTTP verb the method answers to. Any other verb
  gets `405 Method Not Allowed` with an `Allow` header naming the right one.
- `allow_guest=True` — skip authentication; the method runs with `user=None`.
- `perm="app.capability"` — require a **permission**. Code asks for a
  capability, never for a role name; an administrator decides which roles hold
  it (`Role.permissions`; System Manager holds `*` — everything). Enforced on
  every call — through the HTTP dispatcher *and* when called directly from
  other Python code (a hook, a script, a test) — there's no call path that
  skips it:

  ```python
  @grunt.whitelist(method="DELETE", perm="grunt.manage_desk")
  async def delete_workspace(name: str) -> bool:
      await grunt.delete_doc("AppMenu", name)
      return True
  ```

- `require=predicate` — for checks that aren't a fixed permission. Receives
  the current user, returns (or awaits to) a bool:

  ```python
  @grunt.whitelist(
      method="POST", require=lambda user: user.id == target_id or grunt.has_perm("grunt.manage_users")
  )
  async def reset_own_or_admin(target_id: str) -> None: ...
  ```

- `roles=[...]` — the older form (any of the role names); apps still use it
  until they move to permissions.

`perm=`/`roles=`/`require=` raise `403` before the method body runs. A
permission opens the *method*; the documents it reads or writes still follow
their DocType rules — permission that depends on the specific document (its
`match`, ownership) belongs to `grunt.has_permission(doctype, action, doc_id)`
or the checks `get_doc`/`save_doc`/`delete_doc` already enforce.

### Choosing the verb

One function answers to one verb. Pick it by what the call does:

| Verb | When | Arguments arrive |
|------|------|------------------|
| `GET` | Reads and changes nothing a user can see (logging, caches, lazily created defaults don't count) | query string |
| `POST` | Creates something, runs an action, sends, imports | JSON body |
| `PUT` | Replaces a whole record the caller already holds | JSON body |
| `DELETE` | Removes something | query string |

- A read whose arguments can be long (a whole document, a script, a filter
  tree) or secret (passwords, tokens) stays `POST`: query strings end up in
  server logs and have a length limit.
- `GET` and `DELETE` take arguments from the query string; a list or an
  object is sent as JSON text and decoded by the dispatcher. `HEAD` is
  answered like `GET`.
- Don't branch on the verb inside the body — when reading and writing are
  different operations, write two functions (`get_settings` / `save_settings`).
- `session_cookie=True` is accepted only with `method="GET"`.
- A tuple, `method=("GET", "POST")`, is only for a URL someone else holds and
  calls with either verb — a link in an already sent email that mail clients
  also POST to (one-click unsubscribe). The first verb is the one the client
  sends.

**Website users.** A user whose roles are all site-only (`Role.site_only`)
gets a 403 from every method that needs a sign-in, unless it is marked
`portal=True` or takes guests (`allow_guest=True`). Mark what your website
pages call for a signed-in visitor — their own account, profile, requests:

```python
@grunt.whitelist(method="POST", portal=True)
async def submit_request(subject: str, text: str) -> str: ...
```

The check is made at the HTTP boundary only: a portal method may call any
other function in Python. The core marks the user's own account methods
(`whoami`, profile, password, e-mail change, two-factor, sessions, passkeys).
A Server Script of type *API* opens to website users with its **Website
users** box; a script file, with a `# Portal: true` header line.

A **Server Script** of type *API* has the same choice in its **HTTP Method**
field (default `POST`); a script file sets it with a `# HTTP Method: GET`
header line.

Existing apps move over with a codemod that adds `method="POST"` to every
`@whitelist` without one and lists the candidates to review for `GET`:

```bash
grunt codemod http-methods --app my_app --dry-run   # show the changes
grunt codemod http-methods --app my_app              # apply them
grunt codemod http-methods --app my_app --candidates  # get_*/list_*… still on POST
```

### Calling from the client

The Desk and an app's frontend call methods with `call` — it knows each
method's verb, sends the arguments the right way and returns the unwrapped
result:

```ts
import { call, ApiError } from '@/core/api'

const total = await call('my_app.api.order_total', { order_id: 'ORD-1' })  // GET
await call('my_app.api.approve_order', { order_id: 'ORD-1' })               // POST

try {
  await call('my_app.api.approve_order', { order_id: 'ORD-1' })
} catch (e) {
  if (e instanceof ApiError && e.status === 403) { /* ... */ }
}
```

Client scripts use the same function as `grunt.call(name, args)`.

`grunt app types my_app` writes two files next to the app's package:
`methods.generated.d.ts` (argument, result and verb types, so `call` is
checked by TypeScript) and `methods.generated.json` (the verbs `call` reads at
runtime). Run it after adding or changing a whitelisted method. For a method
missing from the registry — a Server Script, an app not yet regenerated —
`call` sends `POST` and, on a `405`, retries once with the verb from `Allow`.

### Permissions

The core declares its own (`grunt.manage_users`, `grunt.manage_email`,
`grunt.manage_backups`, … — `grunt/permissions/perms.py`); an app declares
its permissions in `hooks.py`:

```python
permissions = [
    {"name": "inventory.manage_assets", "label": "Manage assets"},
]
```

and checks them with `@grunt.whitelist(perm=...)` or in code:

```python
if not await grunt.has_perm("inventory.manage_assets"):
    grunt.throw(_("You may not manage assets"))
```

Checking a permission nobody declared raises `KeyError` — a typo must not
silently lock everyone out. A user may add to a role only the permissions they
hold themselves.

### Response schemas (`Schema`)

Declare once which fields of a document a whitelisted method exposes, instead
of rebuilding the same dict literal in every endpoint:

```python
from grunt.document.schema import Schema


class UserPublic(Schema):
    fields = ("name", "email", "full_name", "roles")


@grunt.whitelist(method="GET")
async def whoami() -> dict:
    user = grunt.get_user()
    return UserPublic.dump(user)


@grunt.whitelist(method="GET", perm="grunt.manage_users")
async def list_users_api() -> list[dict]:
    # A list row holds only the fields asked for and no child tables (`roles`),
    # so the schema reads whole documents - one read per user, keep the page small.
    rows = await User.get_list(fields=["name"], limit=50)
    return UserPublic.dump_many([await User.get_doc(r.name) for r in rows])
```

`Schema` is a straight identity mapping (output key == field name) — it
doesn't rename or alias fields. If a response needs different key names than
the underlying document, build that dict by hand.

---

## Notifications & real-time

### `grunt.notify(users, subject, message, doctype, doc_id, channels)`

Notify users. By default this uses the `in_app` channel: a bell row (`NotificationLog`) plus a realtime ping after the commit. Pass `channels=("in_app", "web_push", "email")` to also reach them by browser push and email, or use a channel an app registered.

Each recipient × channel becomes a `NotificationDelivery` row. The row records whether the notification was sent, queued, skipped (with a reason) or failed. The email queue and the push sender update the row once the message actually goes out.

Returns the names of the bell rows created.

```python
await grunt.notify(
    users=["manager@company.com"],
    subject="New order requires approval",
    message=f"Order #{order['name']} is waiting for your approval.",
    doctype="Order",
    doc_id=order["id"],
)
```

An app adds its own channel (SMS, a messenger) in `hooks.py`:

```python
notification_channels = ["my_app.sms.SmsChannel"]
```

The class subclasses `grunt.notification.channels.Channel`. It sets a `name` and a `label` and implements `send(session, recipient, message, *, delivery)`, which returns an `Outcome` (`Sent`, `Queued`, `Skipped` or `Error`). A queued channel later settles its row with `grunt.notification.delivery_log.settle({"name": delivery}, "Sent")`.

### `grunt.publish(user, event, data, message, type)`

Send a transient WebSocket message to one user.

```python
await grunt.publish(
    user=grunt.get_user().email,
    event="msgprint",
    message="Document saved successfully",
    type="success",
)
```

---

## Current user (`grunt.get_user()`)

```python
user = grunt.get_user()  # the User the request/task runs as; 401 when there is none
user.email
user.full_name
user.roles  # list of role names
user.has_role("Manager", "Accountant")  # bool
```

---

## Context outside a request

Inside a controller method, hook, or whitelisted call, `grunt.get_doc` /
`grunt.db` / `User.get_list()` / etc. already know which session, engine, and
user to use — it's set up for you before your code ever runs. Writing a CLI
command or a background task means setting that context up yourself first:

```python
# user - a User document or an email (as frappe.set_user)
async with grunt.context(session, engine, "jane@example.com"):
    await grunt.get_doc("Invoice", invoice_id)

# No specific user — run as the internal system identity (bypasses
# per-user permission checks, same as an "All"/no-permissions doctype):
async with grunt.system_context(session):
    await grunt.new_doc("ActivityLog", {...})
```

When a **user's** request needs more than that user's rights (a public counter,
a lookup across documents they can't open), say so with `grunt.sudo` instead of
`system_context` - it requires a reason and records who, why and where in the
Access Log (action "Elevated"):

```python
async with grunt.sudo("count open appeals for the public counter"):
    total = await grunt.db.count("MltAppeal", {"status": "Open"})
```

Keep `system_context` for code with no user behind it: background tasks,
scheduler jobs, bootstrap and migrations.

A helper that's always called from *somewhere* with an already-active context
(the common case — most functions called from a controller or a whitelisted
method) shouldn't take `session` as its own parameter at all. Read it via
`grunt.get_session()` instead of threading it through every call:

```python
async def get_user_by_email(email: str) -> User | None:
    async with grunt.system_context(grunt.get_session()):
        found = await User.get_list(filters={"email": email}, limit=1)
        return found[0] if found else None
```

Reserve an explicit `session` parameter for code that's genuinely called
*without* an active context: a background task with its own freshly-created
session (`async_session_factory()`), a scheduler job, or site bootstrap/
migration code — none of these have anything to read `require_session()` from.

### Public REST routers — `GruntRouter`

Routes defined via `GruntRouter()` (instead of a plain FastAPI `APIRouter()`)
get `grunt.context` activated automatically for the whole request — no manual
`async with grunt.context(...)` needed inside the route body:

```python
from grunt.api.router import GruntRouter

router = GruntRouter()  # requires an authenticated user
router = GruntRouter(optional_auth=True)  # guests allowed; context still set up
```

Routes that still need a *real* user even on an `optional_auth=True` router
keep their own `Depends(current_user)` — `optional_auth` only controls
whether the router activates context for guests, not whether a given route
requires one.

---

## Error handling

### `grunt.throw(message, code="ERROR", title="")`

Raise a user-facing error. `code` picks the HTTP status (`VALIDATION_ERROR` → 422,
`NOT_FOUND` → 404, `PERMISSION_DENIED` → 403, `CONFLICT` → 409, `UNAUTHORIZED` → 401).

```python
if self.amount <= 0:
    grunt.throw("Amount must be greater than zero", code="VALIDATION_ERROR")
```

---

## Meta

### `grunt.get_meta(doctype)`

Return the DocType definition (Pydantic model).

```python
meta = await grunt.get_meta("Invoice")
field_names = [f.fieldname for f in meta.fields]
```

---

## Translation

### `grunt._(source)`

Translate a string using the current request locale.

```python
msg = grunt._("Document saved")
```
