# Creating an App

An **App** in Grunt is a set of DocTypes, controllers, hooks, and background tasks that extend the framework. Apps are installed on top of Grunt, similar to plugins.

## Scaffold a new app

```bash
grunt app create my_crm --title "CRM" --description "Customers and deals" \
  --icon handshake --depends-on letter --required-grunt ">=0.27"
```

Every question has a flag. With `--yes`, or without a terminal (a script, an
AI agent), nothing is asked: what the flags leave out takes its default -
the title from the name, author and email from `git config`, icon `package`,
module = the name, `required_grunt` = `>=` this framework's major.minor
(`--required-grunt ''` - any version).

This creates the following structure inside `apps/my_crm/`:

```
apps/my_crm/
├── my_crm/               ← Python module
│   ├── doctypes/
│   │   └── Customer/
│   │       ├── Customer.json
│   │       └── Customer.py
│   ├── tasks.py          ← Background tasks
│   └── hooks.py          ← Event hooks
├── tests/conftest.py     ← make_app_fixtures (grunt.testkit)
└── pyproject.toml      ← Package + app manifest ([tool.grunt])
```

### Adding parts later

The rest of an app's skeleton comes from commands too - not hand-made files:

```bash
grunt doctype scaffold Customer --app my_crm --field "full_name:Data:Full name" \
  --field "email:Data"                         # a DocType with these fields
grunt doctype scaffold CrmSettings --app my_crm --singleton \
  --label "CRM settings" --field "enabled:Check"   # settings: one record per site
grunt app add api --app my_crm                 # my_crm/api.py (whitelisted methods)
grunt app add frontend --app my_crm            # tsconfig.json for desk/ (replaces jsconfig.json)
grunt app add file-source scanner --app my_crm --label "Зі сканера" \
  --icon scan-line --wide                      # file_sources/scanner.ts + desk/ScannerDialog.vue
```

`--field` is `NAME:TYPE[:LABEL]`, repeatable; the rest of a field (options,
default, description) - in the JSON or the DocType constructor. A file source is
a way to add a file shown in every «add a file» menu: the dialog component gets
`FileSourceProps` and emits `files` (`File[]`) or `cancel`; the host uploads them.
None of these commands overwrites a file without `--force`.

## App manifest (`pyproject.toml`)

The standard `[project]` table holds the name, description and authors;
`[tool.grunt]` adds what only Grunt needs. A directory under `apps/` is an app
when its `pyproject.toml` has `[tool.grunt]`.

```toml
[project]
name = "my_crm"
dynamic = ["version"]
description = "Customer Relationship Management"
authors = [{ name = "Your Name", email = "you@example.com" }]

[tool.grunt]
title = "My CRM"
depends_on = []                 # app names or { name = "cms", url = "https://..." }
# required_grunt = ">=0.5"      # PEP 440 specifier; an incompatible app is not loaded
# modules = ["my_crm"]          # default: [<app directory name>]
```

The version comes from git tags `vX.Y.Z` (`grunt release --app my_crm`); an
untagged repository reports `0.1.devN+g<hash>`. The sidebar icon (a Lucide
name) and colour live in the `AppMenu` record of `fixtures/00_workspace.json`;
without a colour one is picked from a palette by the workspace name.

A user sees only the parts of the menu they can open. A sidebar item shows
when they may read its DocType (through a role or a document shared with them),
may run its report, or may open its page. An item's `roles` (comma-separated)
narrow it to those roles. The menu's own `roles` hide the whole app from
everyone else, and an app with nothing visible left drops out of the app list.
Users with `grunt.manage_desk` see every item, since they edit the menus.

## Extending another app

An app can live inside another app's menu instead of having its own entry in
the app list (an integration, an add-on module):

```toml
[tool.grunt]
title = "Crystal Finance"
extends = ["inventory"]   # implies depends_on = ["inventory"]
# workspace = false       # default when extends is set: no AppMenu of its own
icon = "landmark"         # lucide icon for the installed apps page (an own AppMenu's icon wins)
```

Its menu items go into an `AppMenu` fixture with `extends` instead of `name`:

```json
{
  "doctype": "AppMenu",
  "records": [{
    "extends": "inventory",
    "sections": [{"section": "Crystal Finance", "icon": "landmark", "after": "Агенти"}],
    "items": [
      {"section": "Crystal Finance", "label": "Картки ОЗ", "link_to": "CrystalFinanceCard", "show_count": true},
      {"section": "Налаштування", "link_to": "CrystalFinanceSettings", "after": "InventorySettings"}
    ]
  }]
}
```

The rows are stored with `source_app` set to the contributing app: the base
app's own sync on `grunt migrate` leaves them alone, and `grunt app uninstall`
removes them. Placement, worked out when the menu is read:

* an item's `after`/`before` - next to the item with that `link_to` (or label);
* otherwise at the end of its section, if the base menu has that section;
* a new section goes after/before the section named in its `sections` entry;
* anything left goes to the end of the menu.

Several apps contributing to one menu are placed in app-name order.

To put settings among the system ones instead of giving the app an icon, extend
the framework's own menu: `extends = ["grunt"]` (no dependency is added for it)
and items in its `Налаштування` section. An app that had its own menu and
switches to `extends` loses that menu on the next `grunt migrate`: the menus
with `app` = the app are removed, with their rows.

A dashboard of your own (`Page` with `"app": "<your app>"`) appears in the
dashboard switcher of every app you extend. `grunt app uninstall` removes the
records an app shipped into core DocTypes - its standard records (`app` = the
app) and its fixture records of DocTypes with `standard_records` (Page,
Report, Print Format, ...) - without touching the files in the app.

### Adding fields to another app's DocType

One file per DocType in a module's `doctype_ext/`, named after the DocType:

```json
// crystal_finance/doctype_ext/Asset.json
{
  "fields": [
    {"fieldname": "cf_card", "label": "Картка ОЗ", "fieldtype": "Link",
     "options": "CrystalFinanceCard", "insert_after": "inventory_number"}
  ]
}
```

`grunt migrate` stores each DocType as its own JSON plus the extension fields
of the site's installed apps (in dependency order); a field goes right after
its `insert_after` field, first when that is `""`, else at the end. Merged fields carry `source_app`:

* a fieldname the DocType already has (its own or another extension's) is
  refused with a `doctype_ext.field_collision` error - prefix your fields
  (`cf_card`, not `card`);
* saving the base DocType in Studio never writes them into its JSON file;
* uninstalling the app removes them and drops their columns; with
  `--keep-data` they leave the DocType on the next `migrate`, the columns stay.

`properties` change attributes of fields the DocType already has:

```json
{"properties": {"inventory_number": {"required": true, "label": "Інв. №"}}}
```

The field remembers the values they replaced (`ext_base`), so the base JSON
is still exported with its own values, and the change is undone when the app
goes. `fieldname` / `fieldtype` can't be changed this way, and an attribute
another app already changes is refused (`doctype_ext.property_refused`).

**Customize in Studio.** [Writing the local changes](#local-changes-and-the-apps-files)
of a DocType puts every part into the app it belongs to: pick **Belongs to app** in a field's properties and
the field is saved into that app's `doctype_ext/<DocType>.json` (placed after
the field it now follows), not into the DocType's JSON; edits of an attribute
another app's `properties` set go to that app's file. The file of an installed
app that has nothing left in the DocType is removed.

Works for core DocTypes too (`User`, ...). Before adding fields to someone
else's table, consider a DocType of your own with a Link to it - shown on its
form as a connection or a sidebar section; a field in the base table is worth
it when it must be filtered or shown in the base list.

### Extending another app's behaviour

Every hook below works on any app's DocType, not only your own:

| `hooks.py` name | What it adds |
| --- | --- |
| `doc_events` | handlers for lifecycle events (`validate`, `on_update`, ...), several apps, by `priority` |
| `doctype_mixins` | methods on the controller class, several apps |
| `override_doctype_class` | a replacement controller class - one app per DocType |
| `doc_actions` | toolbar buttons (`@doc_action(doctypes=[...])`) |
| `doctype_js` | client scripts for the form |
| `sidebar_sections` | panels in the form sidebar |
| `scheduler_events` | background jobs |
| `auth_providers` | sign-in methods ([Authentication providers](auth-providers.md)) |

```python title="crystal_finance/hooks.py"
doctype_mixins = {"Asset": ["crystal_finance.asset.AssetFinance"]}
```

```python title="crystal_finance/asset.py"
class AssetFinance:
    async def validate(self) -> None:
        await super().validate()  # the rest of the chain: other mixins, the Asset controller
        ...

    def card_status(self) -> str: ...
```

The registry builds `class Asset(<mixins>, Asset)` the first time the
controller is needed, the mixin of the app loaded last in front; a mixin
method that calls `super()` keeps the base behaviour and the other apps'
mixins. `grunt.get_doc(Asset, name)` returns the extended class too. Prefer
mixins (or `doc_events`) to `override_doctype_class`: a second app overriding
the same DocType is refused with a `document.override_conflict` error.

## Defining DocTypes

Create a JSON file in `my_crm/doctypes/Customer/`:

```json title="my_crm/doctypes/Customer/Customer.json"
{
  "name": "Customer",
  "label": "Customer",
  "module": "my_crm",
  "title_field": "full_name",
  "fields": [
    {"fieldname": "full_name", "label": "Full Name", "fieldtype": "Data", "required": true, "in_list_view": true},
    {"fieldname": "email", "label": "Email", "fieldtype": "Data", "in_list_view": true},
    {"fieldname": "phone", "label": "Phone", "fieldtype": "Data"},
    {"fieldname": "status", "label": "Status", "fieldtype": "Select",
     "options": "Lead\nProspect\nCustomer\nInactive", "in_list_view": true}
  ],
  "permissions": [
    {"role": "Sales", "actions": ["read", "write", "create", "print", "export"]}
  ]
}
```

DocType names are global across the site: a name the core, another installed
app or the site itself (a DocType made in the desk) already uses makes
`grunt app install`, `grunt migrate` and `grunt site create` stop with the list
of clashing owners - rename one of them. Not a clash: a DocType moving between
apps with `adopts` (in an app that `depends_on` the old owner), and a DocType
made in the desk in one of the app's modules and written to the app's files -
the app's JSON is that same DocType.

DocTypes that share a table (the same `table_name`) must give a field they both
have the same column type and length. Saving one that differs is refused (422),
and files that differ - from each other or, for a new DocType, from one made on
the site - stop the same three commands; `grunt doctype sync` refuses them too.
A conflict the site already stores is an error on every `grunt migrate`, and the
DocTypes in it are not synced until one of them is changed.

`actions` lists what the role may do: `read`, `select` (search a Link field's
values only), `write`, `create`, `delete`, and - granted separately from read -
`export`, `import`, `print`, `share` and `report` (reports on this DocType).

`share` lets a user give others access to one document - a user, everyone
holding a role, or every signed-in user; read or edit; optionally until a date
and with the right to share further. A share never hands out more than the
sharer has: sharing for reading needs `read`, for editing - `write`. A public
link (for guests) needs `share` and `write`.

Then sync the DocType to create the database table:

```bash
grunt doctype sync Customer
```

### Local changes and the app's files

Saving a DocType in the desk changes this site only - in development and in
production alike. The site remembers what the app's files gave at the last sync,
so the difference is known: the DocType form shows **Local changes: N**, and its
menu has

* **Write to app files…** - tick what goes into the app's JSON (and the
  `doctype_ext/` files of other apps); the rest stays on the site. A DocType made
  on the site is written whole. Then commit the files yourself;
* **Discard local changes** - back to the app's definition. Columns with data stay.

`grunt migrate` brings a new release in and keeps the local changes. When the
site and the app changed the same thing, the site's value stays and the change is
marked as changed in the app too. A field the app removed goes, edited here or not.

Writing is refused when the files are newer than the last sync (after a
`git pull`) - run `grunt migrate` first - and when the ticked changes don't fit
together, e.g. an index over a field left out.

A change marked *origin unknown* on a core DocType may be an old difference from
the framework's file that nobody made: it is not ticked by itself. Moving a
DocType to another module is not written either - its folder holds code.

In production the written files are uncommitted changes, and `grunt update` to a
release stops at them: commit and push them first.

```bash
grunt doctype diff                               # every DocType changed on the site
grunt doctype diff Customer
grunt doctype export Customer --to-app           # all of its changes
grunt doctype export Customer --to-app --only fields.phone
grunt doctype discard Customer
```

The first `grunt migrate` after updating from a version without local changes
still takes an app's DocType from its files: put changes made on a production
site into the app before that update.

## Adding a controller

Create a Python file next to the DocType JSON:

```python title="my_crm/doctypes/Customer/Customer.py"
from grunt.document.base import Document


class Customer(Document):
    async def validate(self) -> None:
        if self.email and "@" not in self.email:
            grunt.throw("Invalid email address")

    async def after_insert(self) -> None:
        await grunt.notify(
            users=[grunt.get_user().email],
            subject=f"New customer: {self.full_name}",
            message=f"Customer {self.full_name} was created.",
            doctype="Customer",
            doc_id=self.id,
        )
```

`grunt doctype sync-types Customer --app my_crm` writes the fields into the
class (the block between `# begin/end: auto-generated types`). A child table
whose DocType has a controller is typed with its class, and its rows are
documents of that class in the controller:

```python
class Deal(Document):
    items: list[DealItem] = []  # Items

    async def validate(self) -> None:
        for item in self.items or []:
            item.amount = (item.qty or 0) * (item.rate or 0)  # stored with the deal
        self.items = [*(self.items or []), DealItem(item_code="FEE", qty=1, rate=10)]  # a new row
```

`Deal.get_doc(name)` gives the same. Below the controller - validation, the
store, `grunt.get_doc("Deal", ...)`, the API, event handlers - the rows are
dicts. A child imported by the parent's module that itself imports the parent
is imported under `if TYPE_CHECKING:`.

## Registering hooks

```python title="my_crm/hooks.py"
from grunt.hooks import on_doc


@on_doc("Customer", "after_insert")
async def on_customer_insert(doc, user, **kwargs):
    """Called after any Customer document is created. *user* - the email of who created it."""
    await grunt.publish(
        user=user,
        event="msgprint",
        message=f"Welcome, {doc['full_name']}!",
        type="success",
    )
```

Hooks are best-effort: an error is logged and the remaining hooks still run -
except for the read hooks, which fail closed. A `before_read` / `after_read`
hook that raises fails the read, so an `after_read` hook may mask a secret and
a `before_read` hook may refuse a read (raise `APIError` or `grunt.throw(...,
code="PERMISSION_DENIED")` - the client gets that status). Any other error is a
500, never the data unmasked.

A hook masks the rows it gets; a query could still tell the value - which rows
match `api_key__like`, or `max(api_key)`. List such fields in the DocType's
`masked_fields`: no one but the system may filter, sort, group, aggregate or
search by them (403), System Manager included.

```json title="my_crm/doctypes/ApiProvider/ApiProvider.json"
{
  "name": "ApiProvider",
  "masked_fields": ["api_key"],
  "fields": [{ "fieldname": "api_key", "fieldtype": "Password" }]
}
```

```python title="my_crm/hooks.py"
@on_doc("ApiProvider", "after_read")
async def mask_key(doc=None, data=None, **kwargs):
    rows = [doc] if doc else data if isinstance(data, list) else [data]
    for row in rows:
        if row and row.get("api_key"):
            row["api_key"] = "********"
```

## Custom document actions

Register a named action in code, then bind it to a DocType from the **Actions**
tab of the DocType editor (a `DocTypeAction` row per button). Bound actions
appear as buttons in the document toolbar.

```python title="my_crm/actions.py"
from grunt.actions import doc_action


@doc_action(
    "send_welcome_email",
    label="Надіслати вітальний лист",
    doctypes=["Customer"],  # or ["*"] for any DocType
    icon="mail",  # lucide icon name
    confirm="Надіслати листа клієнту?",  # optional confirm dialog
    requires="write",  # the rule action needed on this document (default "read")
    perm="my_crm.send_mail",  # optional — a permission declared in hooks.py
)
async def send_welcome_email(doc: dict, *, args: dict) -> dict:
    # ... send mail ...
    return {"message": "Лист надіслано", "refresh": False}
```

Point `hooks.py` at the module so the decorators run on startup (and declare
the permission it checks):

```python title="my_crm/hooks.py"
doc_actions = ["my_crm.actions"]
permissions = [{"name": "my_crm.send_mail", "label": "Send mail to customers"}]
```

Who may run it is checked on the server: `requires` against the DocType's
rules on that very document (its row condition included), `perm` against the
user's roles' permissions. The older `roles=[...]` (any of them) still works;
a user holding every permission (`*`, System Manager) passes it.

The handler receives the document as a plain `dict` (`doc["doctype"]` and
`doc["name"]` are always set). Return a `dict` (`message` is toasted,
`refresh` != `False` reloads the form, `copy` is written to the clipboard,
`open_url` - an http(s) or site-relative URL - is opened in a new tab, e.g. a
file to download), a
bare string, or nothing. A binding row may override `label` / `group` /
`variant` and add a JS `condition` (evaluated against `doc` on the client) to
show the button conditionally.

Core ships three generic actions you can bind to any DocType without writing
code: `core.duplicate`, `core.recalc` (re-save so formulas/hooks re-run) and
`core.copy_reference`.

## Document connections (the "Зв'язки" panel)

The form shows related documents grouped in a panel with live counts and a
"+ Новий" shortcut. Two ways to configure it:

* **Zero config** — any DocType with a Link field back to yours is surfaced
  automatically.
* **Explicit** — add rows to the DocType's **Зв'язки** tab (`DocTypeLink`):
  `link_doctype`, `link_fieldname` (the Link field on the other side),
  optional `group` / `label`. For a link that lives on a *child table*, also
  set `parent_doctype` (the child DocType) and `table_fieldname`. Once any row
  is declared, the table is authoritative — derivation stops.

Counts and previews come from `grunt.document.connections.get_connections`.

**Placement:** set **Показувати панель «Зв'язки» в цій вкладці** on a `Tab`
field to render the panel at the top of that tab. If no tab opts in, it
renders at the top of the first tab.

## Sidebar sections

Add rows to the document sidebar without writing any Vue. A section is a
function that returns `label → value` rows; the desk draws every section the
same way. The framework fills the property list at the top of the sidebar
(status, workflow state, ID, website page) through this same hook.

```python title="my_crm/hooks.py"
sidebar_sections = [
    {
        "name": "deal_totals",
        "label": "Totals",
        "method": "my_crm.sidebar.deal_totals",
        "doctypes": ["Customer"],  # omitted - every DocType
        "roles": ["Sales"],  # omitted - everyone who can read the document
    },
]
```

```python title="my_crm/sidebar.py"
import grunt


async def deal_totals(doctype: str, doc_id: str, doc: dict) -> list[dict]:
    won = await grunt.db.count("Deal", {"customer": doc_id, "status": "Won"})
    return [
        {"label": "Won deals", "value": won, "link": f"/app/crm/Deal?customer={doc_id}"},
        {"label": "Tier", "value": doc.get("tier"), "indicator": "green"},
    ]
```

The document has already passed the read check. Return `None` or `[]` to hide
the section. `link` is a desk path (opened in place) or a URL (new tab);
`external: True` opens a `/` path in a new tab too (a website page, not a desk
route). `indicator` (green, red, orange, yellow, blue, gray, success, danger…)
shows the value as a coloured badge, `copy: True` adds a copy button,
`mono: True` uses a monospace font, `tooltip` shows on hover. A section that
raises is logged and skipped.

**Placement and order.** By default a section gets its own heading below the
built-in blocks (`"placement": "section"`). With `"placement": "properties"`
its rows join the property list at the top, without a heading. `"order"`
(default 50, lower first) sorts sections and property rows; the core rows are
`status` (0), `id` (10) and `web_page` (20):

```python title="my_crm/hooks.py"
sidebar_sections = [
    # Between the status and the ID.
    {"name": "tier", "method": "my_crm.sidebar.tier", "placement": "properties", "order": 5},
    # Same name as a core row - replaces it.
    {"name": "id", "method": "my_crm.sidebar.customer_no", "placement": "properties", "order": 10},
]
```

The sidebar reloads after every save, so the rows follow the document.

## First-steps checklists

A **Module onboarding** record is a checklist shown on the app's home and on
the desk home until its steps are done (or someone hides it). It is a standard
record, so mark it **Standard**, pick the app, and it ships as files.

Each step has an **Action**: *Create Entry* and *Update Settings* complete by
themselves - once a record of the DocType exists, or the settings field is
filled in (or equals **Expected value**); *Go to Page*, *View Report*, *Read
Docs* and *Watch Video* count once opened. Any step can be skipped.
**Progress** is either the site's (one shared setup checklist) or each user's
(a step counts the user's own records).

## Documents as JSON

Every document the API returns is a JSON object that names its own DocType —
child rows included — and that JSON is enough to build the document again:

```python
doc = await grunt.get_doc("Deal", "D-0001")
# {"doctype": "Deal", "name": "D-0001", ..., "items": [{"doctype": "DealItem", ...}]}

deal = await grunt.get_doc({"doctype": "Deal", "title": "Big one", "items": [...]})
await deal.insert()  # an unsaved controller - `create` permission checked
deal.as_dict(), deal.as_json()
```

`doctype` is therefore a reserved fieldname: a field naming *another* DocType
is called `ref_doctype`.

## Standard records (configuration as files)

Reports, pages, print formats, web forms, scripts, notification rules,
workflows, email templates — every DocType with **Standard records**
(`"standard_records": true`) — can ship with the app. Mark a record
**Standard** and pick its **App**; in developer mode (`DEBUG=true`) each save
writes it to the app:

```
my_crm/records/report/deals_by_stage/
  deals_by_stage.json      ← the document's JSON (no system columns)
  query.sql                ← each non-empty Code field as a file of its own
```

Deleting the record, or unmarking it, removes the folder. `grunt migrate`
applies the folders: missing records are inserted, changed ones updated —
the files are the source of truth — unchanged ones are not touched. Commit
the folder with the app's code.

## Fixtures (shipping data records)

Records that are part of the app's data — roles, home pages, seed rows — live
in `my_crm/fixtures/*.json` (and in its sub-folders, see below) and are applied
on install/migrate, in path order:

```json title="my_crm/fixtures/00_roles.json"
{"doctype": "Role", "records": [{"name": "Sales Manager"}]}
```

Besides permissions, a role can carry:

- `home_page`: where its users land after signing in (`/app/my_crm`, or a website path such as `/cabinet`).
- `site_only`: a portal role. Users whose roles are all site-only stay on the website and never get `/app`; over HTTP they may call only methods marked `@grunt.whitelist(..., portal=True)` or open to guests.
- `disabled`: switches the role off without taking it away from users.

A `RoleProfile` is a set of roles handed out together. A user's profiles add
their roles after the ones assigned by hand, and saving a profile updates
every user who holds it. `SystemSettings.default_role_profile` gives a profile
on self sign-up.

A plain file is a **seed**: missing records are inserted, existing ones are
never touched. To keep records built in the UI in sync with the app code,
declare them in `hooks.py` and export them from a site:

```python title="my_crm/hooks.py"
fixtures = [
    {"doctype": "Role", "filters": {"name__in": ["Sales Manager"]}, "folder": "00_roles"},
    {"doctype": "Workflow", "filters": {"document_type": "Deal"}, "folder": "02_workflow"},
    "LeadSource",  # every record, written to lead_source/
]
```

```bash
grunt fixtures export my_crm [--site mysite]
```

Each entry is written to a folder of its own, one file per record named after
it, so branches that change different records never conflict:

```
my_crm/fixtures/00_roles/sales_manager.json
my_crm/fixtures/02_workflow/deal_approval.json
my_crm/fixtures/lead_source/cold_call.json
my_crm/fixtures/lead_source/referral.json
```

Exporting again rewrites only the files whose record changed and removes the
files of records the site no longer has — so a folder belongs to its entry;
keep hand-written seed files out of it. Two entries cannot share a folder.

Exported files carry `"sync": true`: on migrate, existing records are updated
to match the file (only when a value differs, fields absent from the file are
left alone). System columns, virtual fields and `Password` values are never
exported; child tables are exported with their rows.

## Adding background tasks

```python title="my_crm/tasks.py"
from grunt.tasks.broker import retryable_task


@retryable_task(max_retries=3, delay=60)
async def sync_customers_from_crm():
    """Sync customers from an external CRM."""
    # ...
    pass
```

Register the task schedule in `my_crm/hooks.py`:

```python
scheduler_events = {
    "cron": [
        {"handler": "my_crm.tasks.sync_customers_from_crm", "expression": "0 */6 * * *"},
    ],
}
```

Each job's last run (status, error, run count) is in **Scheduled Job State**.
The **Scheduled Job Log** keeps every run only of jobs that fire at most
hourly; a job that fires more often (`* * * * *`, `*/5 * * * *`) leaves a
row there only when it fails. Set `"log_runs": True` (every run) or `False`
(failures only) in the item to override this.

To retry a plain `@task` only for one send, choose the policy when you enqueue it:

```python
from grunt.tasks.broker import with_retry

await with_retry(sync_customers_from_crm, max_retries=5, delay=30).kiq()
```

A failed job can be run again from the desk. The **Error Log** row of a
failed background task has **Retry**: the same task with the same arguments
(a System Manager may edit them first). A scheduled job has **Run now** in
**Scheduled Job State** and **Scheduled Job Log**. A task whose arguments
are not plain JSON or exceed 64 KiB is logged without them and cannot be
retried.
