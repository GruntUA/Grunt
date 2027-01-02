# Notifications

All notifications are configured in **Notification** rules. A rule defines:

- **When** it fires: an event on a document, or an event raised from code.
- **Who** receives it: rows in its **Recipients** table.
- **What** they receive: a Jinja subject and message.
- **How** it is delivered: rows in its **Channels** table.

Each delivery is logged in **Notification Delivery**: one row per recipient and channel, with a status (Sent, Queued, Skipped with a reason, or Error).

## Events

| Event | Fires |
|---|---|
| `after_insert`, `after_save` | when a document of the rule's type is created or saved |
| `on_transition` | on a workflow transition (only the **Workflow actions** listed, if any); templates also get `action`, `from_state`, `to_state`, `from_label`, `to_label`, `comment` |
| `on_approval` | on an approval that does not change the state yet, and when an edit cancels approvals (`cancelled` is true); templates get the same as `on_transition`, plus `approved`, `needed` and `cancelled` |
| `value_change` | when a saved document's **Field** changed; with **From value** / **Changed to** only that change (empty: any). Templates also get `before`, the document as it was: `{{ before.status }} → {{ doc.status }}` |
| `days_before`, `days_after` | once a day, N days before or after a date field |
| `minutes_before`, `minutes_after` | N minutes before or after a date-and-time field (checked every 5 minutes; once per moment, so a document moved to another time is notified again) |
| `code` | when code triggers the rule's **Code event** (`event_key`) |

## Recipients

Each row in the **Recipients** table adds recipients of one kind:

- **Author**: the document's owner.
- **Role**: every active user with the role.
- **User group**: every active member of the group (`UserGroup`). A group gives no permissions, and its manager keeps the member list.
- **User**: one user.
- **Document field**: the user or email address in a field of the document. The value can also come through a link, e.g. `client.email`.
- **Email**: a literal email address.
- **Assignees**: users with open ToDos on the document.
- **Followers**: users who follow the document.
- **Previous actor**: on a workflow transition, whoever performed the previous workflow action.
- **Next actors**: on a workflow transition, users who can take the next step and can read the document.
- **Event recipients**: the users the code passes when it triggers the event.

A row may have a condition, e.g. `doc.priority == 'High'`. Deactivated accounts are skipped unless an **Email** row names them. The user who caused the event is skipped unless **Also notify who did it** is checked.

## Templates

The subject and message are Jinja templates, rendered in a sandbox, in each recipient's language. They can use:

- `doc`: the document;
- `doctype`;
- `event`;
- `title`: the document's title;
- `actor`: the name of the user who caused the event;
- `actor_email`;
- `url`: a link to the document;
- the event's own variables.

`{{ _('…') }}`, `ngettext` and `pgettext` translate. A channel row can override the text, e.g. with a short SMS message.

## Code events

Code does not compose a notification itself. It triggers an event, and the event's rules decide everything else:

```python
from grunt.notification.events import trigger

await trigger(
    "my_app.order.paid",
    doc=order,
    doctype="Order",
    recipients=[order["customer_email"]],  # "Event recipients"
    extra={"amount": order["total"]},  # template variables
)
```

Any value in `extra` may be a callable. A callable is evaluated in each recipient's language, which is useful for text the code builds itself.

An app registers its events in `hooks.py`:

```python
notification_events = [
    {
        "key": "my_app.order.paid",
        "label": "Order paid",
        "doctype": "Order",
        "variables": ["amount"],
    },
]
```

It also ships a *standard* rule for each event, in `<module>/records/notification/<name>/<name>.json`. In developer mode, saving the rule in the desk writes this file for you.

If no rule for an event is enabled, the event sends nothing.

### Standard rules on a site

`grunt migrate` brings standard rules in line with the app's files. Two exceptions:

- A rule an administrator edited on the site is marked **Changed on this site**, and migrate keeps it as edited.
- **Reset to standard** discards the local edits and follows the app's files again.

## Channels

The core ships four channels: `in_app` (the bell), `web_push`, `email` and `webhook`.

- **Email** can attach the document as a PDF (**Attach the document as PDF**, with a **Print format** or the default one) and the files attached to the document (**Attach the document's files**, up to 10 MB in all), and can be sent from a chosen mailbox (**Send from**).
- **Webhook** posts once per notification, not once per recipient, to the `OutgoingWebhook` chosen on the channel row. Create that webhook with the event `notification`. The JSON body carries `notification`, `subject`, `message`, `doctype`, `doc_id`, `url` and `recipients` (a count). Delivery goes through the outbox, so it is retried and logged in WebhookLog. Slack, Teams or a bot that takes a POST all work this way.

**After sending:** **Set field** = **To value** writes into the document once someone was notified (e.g. `reminder_sent` = `1`). The write goes straight to the database, without save hooks, so it doesn't set the rule off again.

An app can add its own channel in `hooks.py`:

```python
notification_channels = ["my_app.sms.SmsChannel"]
```

A channel subclasses `grunt.notification.channels.Channel`:

- It sets `name` and `label`.
- It implements `send(session, recipient, message, *, delivery)`, which returns an `Outcome`.
- A queued channel settles its delivery row later with `grunt.notification.delivery_log.settle`.

## Personal settings

Each person decides which notifications they get, and through which channels.

- **Notification settings** (profile → **Preferences**, or the gear in the bell) is a table of rules × channels. A switch turns one rule off in one channel. The first row, **All notifications**, turns a whole channel off, the bell included.
- **Don't send these** on a bell item turns its rule off in every channel.
- The **Unsubscribe** link in a letter turns the rule off for email, or every notification email.

All three write `NotificationPreference` rows (`email`, `notification`, `channel`; an empty field means "all"). The dispatcher skips what is off and logs the delivery as **Skipped** with the reason "Turned off in the recipient's settings". An administrator sees and deletes the rows in **Notification Preference**.

A rule marked **Mandatory** ignores all of this: it can't be switched off, and its letters carry no unsubscribe link. Use it for approvals and deadlines.

The table lists a rule when it is enabled, sends to people (not only to a webhook), and is about a DocType the person can read. Rules on code events have no DocType, so they are always listed.

**Email digest:** unread notifications in one letter, every morning at 08:00 (**Daily**) or on Mondays (**Weekly**). Each person picks it in the profile (**Email digest**). Empty means the site default, **System Settings → Notifications → Default digest**, which is **Never** out of the box.

**Auto-follow:** the profile's **Follow documents I create / comment on / assigned to me / shared with me** add a `DocFollow` row when that happens. A followed document notifies about its changes and comments (the standard rules **Followed document changed / commented**). All four are off by default. Only documents of DocTypes that keep an activity log are followed, and never child or single DocTypes.
