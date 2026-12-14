# Automations

An **Automation** runs a chain of steps when something happens to a document,
or on a schedule. Typical uses: close a task, then create a follow-up and tell
the manager; raise the priority three days before a deadline; post to a
webhook every Monday. It needs no code. Create an `Automation` record in Desk
(*Tasks and automation → Automations*). Every run is logged in
**Automation Run**.

An automation adds no new notification, webhook or assignment machinery. Its
steps call the ones the framework already has. A notification step runs a
`Notification` rule and a webhook step queues an `OutgoingWebhook`, so each is
still configured in one place.

## When

| Trigger | Runs |
|---------|------|
| Created | after a document of the type is inserted |
| Saved | after an insert or an update |
| Updated | after an update |
| Field changed | after an update that changed **Field**. *From value* / *To value* narrow it (empty means any) |
| Deleted | after a delete. The steps see the document as it was |
| Workflow transition | after a workflow transition. *Workflow actions* (one per line) narrow it |
| Days before / after date | daily at 08:00, for each document whose *Date field* is *Days* away. *Every year* compares day and month only |
| Schedule | on a cron expression in site time (`0 9 * * 1` is Mondays at 09:00). There is no document |

**Condition (Python)** gates the run. It sees `doc`, `before` (the values
before the save, empty on insert), `user` and `trigger`, for example
`doc.status == 'Open' and before.status != 'Open'`. If the condition itself
fails with an error, the run is logged as *Failed* with the reason. It is not
silently skipped.

## Steps

Steps run in order. Each step can have an **Only if** condition, which sees the
same names plus `steps`, the outputs of earlier steps by their number:
`steps[2]['name']`. Text parameters marked as templates are rendered with
Jinja on the same names: `Follow-up: {{ doc.description }}`.

| Step | Does |
|------|------|
| Change fields | Saves the document with new values. Validation, controller hooks, versions and its own events run as for any save |
| Create a document | Inserts a document of any type. Its output is `{doctype, name}` |
| Add to a number | Adds *By how much* to a number field (a negative amount subtracts) |
| Send a notification | Runs a `Notification` whose event is **automation**: its recipients, text and channels |
| Call a webhook | Queues an `OutgoingWebhook` whose event is **automation**. It is sent after the run, retried, and logged in Webhook Log |
| Assign | Creates a ToDo for a user, a role's holders, a user group, or the user named in a field |
| Run a server script | A `ServerScript` of type **Automation**. It sees `doc`, `before`, `steps` and `trigger`. Whatever it puts in `grunt.response` becomes the step's output |
| Run a document action | Any `@doc_action` registered for the type, with its arguments. Permissions are checked as for the button |

A step that needs a document can't be used on a schedule. The form refuses it
when you save.

### A step of your own

An app registers more step types in code. They appear in the step list for the
DocTypes they fit:

```python
from grunt.automation.steps import StepContext, StepError, automation_step


@automation_step(
    "shop.reserve_stock",
    label="Reserve stock",
    doctypes=["Order"],
    params=[
        {
            "fieldname": "warehouse",
            "label": "Warehouse",
            "fieldtype": "Link",
            "options": "Warehouse",
            "required": True,
        }
    ],
)
async def reserve_stock(ctx: StepContext, params: dict) -> dict | None:
    if not ctx.doc:
        raise StepError("No order")
    ...
    return {"message": "Reserved", "output": {"reservation": name}}
```

Besides a field type, a param can name a `control` that the editor shows
instead. `field` picks a field of the document (narrow it with `fieldtypes`).
`field_values` edits `{field: value}` pairs (set `doctype_param` to take the
fields from another param's DocType). `templatable: True` renders the value
with Jinja before the handler gets it. `validate(params, doctype)` runs when
the automation is saved.

## How a run works

- **After the commit, in its own transaction.** The triggering save writes an
  outbox message, and the run starts once that save commits. A rollback runs
  nothing, and a slow step never holds up the user's save. The whole run
  commits together with removing the message from the queue. If the process
  crashes, the run starts again from the beginning instead of half-way.
- **Each step in a savepoint.** A failed step is rolled back on its own and
  logged with the reason. With **Stop on error** (the default) the remaining
  steps are skipped; without it they still run. The run's status is
  *Success*, *Partially failed*, *Failed* or *Skipped*.
- **As whom.** *Run as* chooses whose rights the steps use: **Triggering
  user** (the default), **Document owner**, or a chosen **User**. On a
  schedule or a date, the triggering user is the automation's author. A run
  started by the system itself acts as the system.
- **No loops.** An automation is never set off by its own steps' writes.
  Automations that set each other off stop after 5 levels; the run that would
  go deeper is logged as *Skipped*, together with the chain.
- **Imports.** A data import with *Mute notifications* still runs automations,
  just as it still runs assignment rules.

## Not yet

These are planned but not built yet. Wait steps and a trial run are tracked in
[#313](https://github.com/GruntUA/Grunt/issues/313). A visual builder, custom
events, *wait for an event* and steps on related documents are tracked in
[#314](https://github.com/GruntUA/Grunt/issues/314).
