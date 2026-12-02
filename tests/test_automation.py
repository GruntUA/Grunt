"""Automation: trigger -> condition -> steps, run after the
commit through the outbox, logged in AutomationRun."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from grunt import outbox
from grunt.automation import runner, scheduler
from grunt.automation.dispatch import MAX_DEPTH, queue_run, trigger_matches
from grunt.automation.index import invalidate
from grunt.claims import claim
from grunt.errors import APIError, ApplicationError
from grunt.hooks import _call_hook
from grunt.i18n import use_language
from grunt.metadata.compiler import OUTBOX_TABLE
from grunt.utils.dates import local_today


@pytest.fixture(autouse=True)
def _fresh_index():
    invalidate()
    yield
    invalidate()


async def _automation(ctx, steps: list[dict[str, Any]], **values: Any) -> str:
    doc = await ctx.new_doc(
        "Automation",
        {
            "title": "Test",
            "ref_doctype": "ToDo",
            "trigger": "Created",
            "is_enabled": True,
            "stop_on_error": True,
            "steps": steps,
            **values,
        },
    )
    await ctx.db._session().commit()
    invalidate()
    return str(doc.name)


async def _deliver(ctx) -> None:
    """Commit, then run the outbox until it is empty (runs queue more runs)."""
    session = ctx.db._session()
    await session.commit()
    for _ in range(20):
        if not await outbox.deliver_due(session):
            return


async def _runs(ctx, automation: str | None = None) -> list[Any]:
    filters = {"automation": automation} if automation else {}
    names = await ctx.db.get_all(
        "AutomationRun", filters=filters, pluck="name", order_by="created_at", limit=None
    )
    return [await ctx.get_doc("AutomationRun", n) for n in names]


def _utc(value: Any) -> datetime:
    when = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _step(step_type: str, condition: str | None = None, **params: Any) -> dict[str, Any]:
    return {"step_type": step_type, "params": params, "condition": condition}


@pytest.mark.asyncio
async def test_field_changed_runs_the_steps_in_order(ctx):
    name = await _automation(
        ctx,
        [
            _step("core.set_values", values={"priority": "High"}),
            _step(
                "core.create_document",
                doctype="ToDo",
                values={
                    "description": "Follow-up: {{ doc.description }} (was {{ before.status }})"
                },
            ),
            _step(
                "core.set_values",
                condition="steps[2]['name']",
                values={"color": "#ff0000"},
            ),
        ],
        trigger="Field changed",
        watch_field="status",
        to_value="Closed",
    )
    todo = await ctx.new_doc("ToDo", {"description": "Call back"})
    await _deliver(ctx)
    assert await _runs(ctx, name) == []  # created, not changed

    await ctx.save_doc("ToDo", todo.name, {"status": "In Progress"})
    await _deliver(ctx)
    assert await _runs(ctx, name) == []  # changed, but not to Closed

    await ctx.save_doc("ToDo", todo.name, {"status": "Closed"})
    session = ctx.db._session()
    await session.commit()
    [row] = [dict(r._mapping) for r in await session.execute(select(OUTBOX_TABLE))]
    assert row["handler"] == "grunt.automation.runner.run_automation"
    await _deliver(ctx)

    [run] = await _runs(ctx, name)
    assert run.status == "Success"
    assert [s.status for s in run.steps] == ["Success", "Success", "Success"]
    assert run.doc_name == todo.name and run.trigger == "Field changed"
    updated = await ctx.get_doc("ToDo", todo.name)
    assert (updated.priority, updated.color) == ("High", "#ff0000")
    follow_up = await ctx.db.get_value("ToDo", {"description__like": "Follow-up%"}, "description")
    assert follow_up == "Follow-up: Call back (was In Progress)"


@pytest.mark.asyncio
async def test_condition_false_queues_nothing(ctx):
    await _automation(
        ctx,
        [_step("core.set_values", values={"priority": "High"})],
        condition="doc.priority == 'Urgent'",
    )
    await ctx.new_doc("ToDo", {"description": "x", "priority": "Low"})
    session = ctx.db._session()
    await session.commit()
    assert list(await session.execute(select(OUTBOX_TABLE))) == []


@pytest.mark.asyncio
async def test_an_automation_does_not_set_itself_off(ctx):
    name = await _automation(
        ctx, [_step("core.set_values", values={"color": "#123456"})], trigger="Saved"
    )
    await _automation(ctx, [_step("core.set_values", values={"priority": "Low"})], trigger="Saved")
    await ctx.new_doc("ToDo", {"description": "x"})
    await _deliver(ctx)
    # Each ran once for the insert and once for the other's save - no more.
    assert len(await _runs(ctx, name)) == 2
    assert len(await _runs(ctx)) == 4


@pytest.mark.asyncio
async def test_a_failed_step_stops_the_rest(ctx):
    name = await _automation(
        ctx,
        [
            _step("core.set_values", values={"description": ""}),  # required
            _step("core.set_values", values={"color": "#00ff00"}),
        ],
    )
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Failed"
    assert [s.status for s in run.steps] == ["Failed", "Skipped"]
    assert run.steps[0].message  # why, in words
    assert (await ctx.get_doc("ToDo", todo.name)).color in (None, "")


@pytest.mark.asyncio
async def test_without_stop_on_error_the_rest_runs(ctx):
    name = await _automation(
        ctx,
        [
            _step("core.set_values", values={"description": ""}),
            _step("core.set_values", values={"color": "#00ff00"}),
        ],
        stop_on_error=False,
    )
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Partially failed"
    assert (await ctx.get_doc("ToDo", todo.name)).color == "#00ff00"


@pytest.mark.asyncio
async def test_doc_action_and_assign_steps(ctx):
    from grunt.auth.users import create_user

    await create_user("anna@example.com", "Str0ngPass!", "Anna", "Test", None)
    name = await _automation(
        ctx,
        [
            _step(
                "core.assign",
                assign_to="User",
                user="anna@example.com",
                description="Check {{ doc.description }}",
            ),
            _step("core.doc_action", action="todo.complete"),
        ],
        condition="not doc.reference_doctype",  # not the task the assignment creates
    )
    todo = await ctx.new_doc("ToDo", {"description": "the invoice"})
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Success", [s.message for s in run.steps]
    assert (await ctx.get_doc("ToDo", todo.name)).status == "Closed"
    assigned = await ctx.db.get_all(
        "ToDo",
        filters={"reference_id": todo.name, "assigned_to": "anna@example.com"},
        fields=["description"],
    )
    assert [a.description for a in assigned] == ["Check the invoice"]


@pytest.mark.asyncio
async def test_webhook_step_queues_the_webhook(ctx):
    webhook = await ctx.new_doc(
        "OutgoingWebhook",
        {
            "doctype_name": "ToDo",
            "event": "automation",
            "url": "https://hooks.example.com/{{ doc.name }}",
            "is_enabled": True,
        },
    )
    name = await _automation(ctx, [_step("core.webhook", webhook=webhook.name)])
    await ctx.new_doc("ToDo", {"description": "x"})
    session = ctx.db._session()
    await session.commit()
    await outbox.deliver_due(session)  # the run - and the webhook it queued
    [run] = await _runs(ctx, name)
    assert run.status == "Success"
    logs = await ctx.db.get_all("WebhookLog", fields=["event"], limit=None)
    assert [log.event for log in logs] == ["automation"]


@pytest.mark.asyncio
async def test_chain_too_deep_is_logged_as_skipped(ctx):
    from grunt.automation import chain

    name = await _automation(ctx, [_step("core.set_values", values={"priority": "High"})])
    todo = await ctx.new_doc("ToDo", {"description": "x"})
    await _deliver(ctx)
    token = chain.chain.set(tuple(f"A{i}" for i in range(MAX_DEPTH)))
    try:
        await queue_run(name, doctype="ToDo", doc=dict(todo), trigger="Created")
    finally:
        chain.chain.reset(token)
    await _deliver(ctx)
    runs = await _runs(ctx, name)
    assert sorted(r.status for r in runs) == ["Skipped", "Success"]
    assert any("A0 → A1" in (r.error or "") for r in runs)


@pytest.mark.asyncio
async def test_broken_condition_is_logged_as_failed(ctx):
    name = await _automation(
        ctx, [_step("core.set_values", values={"priority": "High"})], condition="doc.nope.x"
    )
    await ctx.new_doc("ToDo", {"description": "x"})
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Failed" and "doc.nope.x" in run.error


@pytest.mark.asyncio
async def test_validation(ctx):
    cases = [
        ({"steps": []}, "at least one step"),
        (
            {"steps": [_step("core.set_values", values={"nope": 1})]},
            "nope",
        ),
        (
            {"steps": [_step("core.set_values", values={"priority": "{{ doc. }}"})]},
            "template error",
        ),
        (
            {"condition": "doc.status ==", "steps": [_step("core.increment", field="description")]},
            "Condition",
        ),
        ({"steps": [_step("core.increment", field="description")]}, "not a number field"),
        (
            {
                "trigger": "Schedule",
                "cron": "0 9 * * 1",
                "steps": [_step("core.set_values", values={})],
            },
            "needs a document",
        ),
        (
            {
                "trigger": "Schedule",
                "cron": "every day",
                "steps": [_step("core.server_script", script="x")],
            },
            "not a cron expression",
        ),
        (
            {
                "trigger": "Field changed",
                "watch_field": "nope",
                "steps": [_step("core.set_values", values={"priority": "Low"})],
            },
            "not a field",
        ),
        ({"steps": [_step("core.wait", amount=0, unit="Hours")]}, "above zero"),
        ({"steps": [_step("core.wait", amount=2, unit="Weeks")]}, "above zero"),
        ({"steps": [_step("core.wait", amount=1.5, unit="Minutes")]}, "above zero"),
    ]
    for values, message in cases:
        with use_language("en"), pytest.raises(APIError, match=message):
            await _automation(ctx, **{"steps": [], **values})
        await ctx.db._session().rollback()

    # An unknown step type is not one of the Select's options (#376).
    with use_language("en"), pytest.raises(HTTPException, match="core.nope"):
        await _automation(ctx, steps=[{"step_type": "core.nope", "params": {}}])
    await ctx.db._session().rollback()


@pytest.mark.asyncio
async def test_schedule_queues_when_due_and_moves_next_run(ctx):
    await ctx.new_doc(
        "ServerScript",
        {"script_type": "Automation", "script": "grunt.response = {'ok': 1}", "is_enabled": True},
    )
    script = await ctx.db.get_value("ServerScript", {"script_type": "Automation"}, "name")
    name = await _automation(
        ctx,
        [_step("core.server_script", script=script)],
        ref_doctype=None,
        trigger="Schedule",
        cron="*/5 * * * *",
    )
    first = _utc((await ctx.get_doc("Automation", name)).next_run)

    assert await scheduler.queue_due(first - timedelta(seconds=1)) == 0
    assert await scheduler.queue_due(first) == 1
    moved = _utc((await ctx.get_doc("Automation", name)).next_run)
    assert moved == first + timedelta(minutes=5)
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Success" and run.steps[0].output == {"ok": 1}


def test_next_run_counts_in_site_time():
    after = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)  # 08:30 in Kyiv
    assert scheduler.next_run("0 9 * * *", after).hour in (7, 9)  # 09:00 local, UTC


def test_trigger_matches_field_change_and_transition():
    rule = {"trigger": "Field changed", "watch_field": "status", "from_value": "Open"}
    assert trigger_matches(rule, {"status": "Closed"}, {"status": "Open"}, {})
    assert not trigger_matches(rule, {"status": "Closed"}, {"status": "Draft"}, {})
    assert not trigger_matches(rule, {"status": "Open"}, {"status": "Open"}, {})
    assert not trigger_matches(rule, {"status": "Open"}, None, {})
    rule = {"trigger": "Workflow transition", "workflow_actions": "Approve\n"}
    assert trigger_matches(rule, {}, None, {"action": "Approve"})
    assert not trigger_matches(rule, {}, None, {"action": "Reject"})


@pytest.mark.asyncio
async def test_hook_without_kwargs_gets_only_what_it_names():
    seen: dict[str, Any] = {}

    async def handler(doctype, doc):
        seen.update(doctype=doctype, doc=doc)

    await _call_hook(handler, "after_update", doctype="ToDo", doc={"a": 1}, before={}, user="u")
    assert seen == {"doctype": "ToDo", "doc": {"a": 1}}


@pytest.mark.asyncio
async def test_notify_step_runs_an_automation_notification(ctx):
    from grunt.auth.users import create_user

    boss = await create_user("boss@example.com", "Str0ngPass!", "Boss", "Test", None)
    rule = await ctx.new_doc(
        "Notification",
        {
            "ref_doctype": "ToDo",
            "event": "automation",
            "recipients": [{"kind": "User", "user": "boss@example.com"}],
            "channels": [{"channel": "in_app"}],
            "subject_template": "New: {{ doc.description }}",
            "message_template": "",
            "is_enabled": True,
        },
    )
    name = await _automation(ctx, [_step("core.notify", notification=rule.name)])
    await ctx.new_doc("ToDo", {"description": "printer"})
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Success", [s.message for s in run.steps]
    bell = await ctx.db.get_all("NotificationLog", fields=["user", "subject"], limit=None)
    # Named by their address in the rule, the bell is the account's.
    assert [(b.user, b.subject) for b in bell] == [(boss.name, "New: printer")]


@pytest.mark.asyncio
async def test_notify_step_refuses_a_document_event_notification(ctx):
    rule = await ctx.new_doc(
        "Notification",
        {
            "ref_doctype": "ToDo",
            "event": "after_save",
            "recipients": [{"kind": "Author"}],
            "channels": [{"channel": "in_app"}],
            "subject_template": "x",
            "is_enabled": True,
        },
    )
    with use_language("en"), pytest.raises(APIError, match="automation"):
        await _automation(ctx, [_step("core.notify", notification=rule.name)])


@pytest.mark.asyncio
async def test_days_before_date_runs_once_a_day(ctx):
    name = await _automation(
        ctx,
        [_step("core.set_values", values={"priority": "Urgent"})],
        trigger="Days before date",
        date_field="due_date",
        days=3,
    )
    today = local_today()
    in_3 = (today + timedelta(days=3)).isoformat()
    due = await ctx.new_doc("ToDo", {"description": "x", "due_date": in_3})
    in_4 = (today + timedelta(days=4)).isoformat()
    await ctx.new_doc("ToDo", {"description": "y", "due_date": in_4})
    await ctx.db._session().commit()
    rule = dict(await ctx.get_doc("Automation", name))

    assert await scheduler.queue_dated(rule, today) == 1
    await _deliver(ctx)
    assert await scheduler.queue_dated(rule, today) == 0  # once a day
    [run] = await _runs(ctx, name)
    assert run.doc_name == due.name and run.status == "Success"
    assert (await ctx.get_doc("ToDo", due.name)).priority == "Urgent"


@pytest.mark.asyncio
async def test_days_before_date_overlapping_runs_queue_once(ctx):
    """A second run before the first one's runs are delivered queues nothing (#382)."""
    name = await _automation(
        ctx,
        [_step("core.set_values", values={"priority": "Urgent"})],
        trigger="Days before date",
        date_field="due_date",
        days=3,
    )
    today = local_today()
    await ctx.new_doc("ToDo", {"description": "x", "due_date": (today + timedelta(days=3))})
    await ctx.db._session().commit()
    rule = dict(await ctx.get_doc("Automation", name))

    assert await scheduler.queue_dated(rule, today) == 1
    assert await scheduler.queue_dated(rule, today) == 0  # not delivered yet
    await _deliver(ctx)
    assert len(await _runs(ctx, name)) == 1


@pytest.mark.asyncio
async def test_days_before_date_checks_the_condition(ctx):
    name = await _automation(
        ctx,
        [_step("core.set_values", values={"priority": "Urgent"})],
        trigger="Days before date",
        date_field="due_date",
        days=3,
        condition="doc.description == 'match'",
    )
    today = local_today()
    in_3 = (today + timedelta(days=3)).isoformat()
    match = await ctx.new_doc("ToDo", {"description": "match", "due_date": in_3})
    await ctx.new_doc("ToDo", {"description": "other", "due_date": in_3})
    await ctx.db._session().commit()
    rule = dict(await ctx.get_doc("Automation", name))

    assert await scheduler.queue_dated(rule, today) == 1
    await _deliver(ctx)
    [run] = await _runs(ctx, name)
    assert run.doc_name == match.name


@pytest.mark.asyncio
async def test_schedule_checks_the_condition(ctx):
    await ctx.new_doc(
        "ServerScript",
        {"script_type": "Automation", "script": "grunt.response = {'ok': 1}", "is_enabled": True},
    )
    script = await ctx.db.get_value("ServerScript", {"script_type": "Automation"}, "name")
    name = await _automation(
        ctx,
        [_step("core.server_script", script=script)],
        ref_doctype=None,
        trigger="Schedule",
        cron="*/5 * * * *",
        condition="trigger == 'never'",
    )
    first = _utc((await ctx.get_doc("Automation", name)).next_run)
    assert await scheduler.queue_due(first) == 0
    # Not run, but the next run still moves on.
    assert _utc((await ctx.get_doc("Automation", name)).next_run) > first


# -- Wait -----------------------------------------------------------------------


async def _outbox(ctx) -> list[dict[str, Any]]:
    session = ctx.db._session()
    return [dict(r._mapping) for r in await session.execute(select(OUTBOX_TABLE))]


async def _wait_over(ctx) -> None:
    """The waits are over: every queued message is due now, then delivered."""
    session = ctx.db._session()
    await session.execute(update(OUTBOX_TABLE).values(due_at=datetime.now(UTC)))
    await _deliver(ctx)


async def _waiting(ctx, steps: list[dict[str, Any]], **values: Any) -> tuple[str, Any]:
    """An automation that waits, set off on a new ToDo: (automation, todo)."""
    name = await _automation(ctx, steps, **values)
    todo = await ctx.new_doc("ToDo", {"description": "Call back"})
    await _deliver(ctx)
    return name, todo


_WAIT_THEN_COLOR = [
    _step("core.create_document", doctype="ToDo", values={"description": "Follow-up"}),
    _step("core.wait", amount=2, unit="Hours"),
    _step("core.set_values", condition="steps[1]['name']", values={"color": "#ff0000"}),
]


@pytest.mark.asyncio
async def test_a_wait_parks_the_run_and_it_goes_on_later(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR)

    [run] = await _runs(ctx, name)
    assert run.status == "Waiting"
    assert [s.status for s in run.steps] == ["Success", "Waiting"]
    assert abs(_utc(run.resume_at) - datetime.now(UTC) - timedelta(hours=2)) < timedelta(minutes=1)
    [row] = await _outbox(ctx)
    assert row["handler"] == "grunt.automation.runner.resume_automation"
    assert row["payload"]["resume_from"] == 2
    assert (await ctx.get_doc("ToDo", todo.name)).color in (None, "")

    # Not due yet - the delivery leaves it.
    await _deliver(ctx)
    assert (await _runs(ctx, name))[0].status == "Waiting"

    await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Success"
    assert [s.status for s in run.steps] == ["Success", "Success", "Success"]
    assert run.resume_at is None
    # The output of a step before the wait is there for the steps after it.
    assert (await ctx.get_doc("ToDo", todo.name)).color == "#ff0000"
    assert await _outbox(ctx) == []


@pytest.mark.asyncio
async def test_the_run_keeps_its_steps_when_the_rule_changes(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    await ctx.save_doc(
        "Automation", name, {"steps": [_step("core.set_values", values={"color": "#0000ff"})]}
    )
    await _wait_over(ctx)
    assert (await ctx.get_doc("ToDo", todo.name)).color == "#ff0000"


@pytest.mark.asyncio
async def test_a_deleted_document_stops_the_waiting_run(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    await ctx.delete_doc("ToDo", todo.name)
    with use_language("en"):
        await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Skipped"
    assert "no longer exists" in run.error
    assert [s.status for s in run.steps] == ["Success", "Skipped"]


@pytest.mark.asyncio
async def test_the_condition_is_checked_again_after_the_wait(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR, condition="doc.status == 'Open'")
    await ctx.save_doc("ToDo", todo.name, {"status": "Closed"})
    with use_language("en"):
        await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Skipped"
    assert "condition" in run.error
    assert (await ctx.get_doc("ToDo", todo.name)).color in (None, "")


@pytest.mark.asyncio
async def test_a_wait_may_skip_the_second_check(ctx):
    steps = [dict(s) for s in _WAIT_THEN_COLOR]
    steps[1] = _step("core.wait", amount=2, unit="Hours", recheck_condition=0)
    name, todo = await _waiting(ctx, steps, condition="doc.status == 'Open'")
    await ctx.save_doc("ToDo", todo.name, {"status": "Closed"})
    await _wait_over(ctx)
    assert [r.status for r in await _runs(ctx, name)] == ["Success"]
    assert (await ctx.get_doc("ToDo", todo.name)).color == "#ff0000"


@pytest.mark.asyncio
async def test_turning_the_automation_off_cancels_the_waiting_run(ctx):
    name, _todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    await ctx.save_doc("Automation", name, {"is_enabled": False})
    await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Cancelled"


@pytest.mark.asyncio
async def test_a_cancelled_run_does_not_go_on(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    [run] = await _runs(ctx, name)
    assert await runner.cancel_run(run.name, "admin@example.com")
    assert not await runner.cancel_run(run.name, "admin@example.com")  # not waiting now
    # Its message is gone too - the log entry may not outlive a long wait.
    assert await _outbox(ctx) == []
    await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Cancelled"
    assert [s.status for s in run.steps] == ["Success", "Skipped"]
    assert (await ctx.get_doc("ToDo", todo.name)).color in (None, "")
    assert await _outbox(ctx) == []


@pytest.mark.asyncio
async def test_a_resume_delivered_twice_runs_once(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    [row] = await _outbox(ctx)
    payload = row["payload"]
    # Another delivery of the same message has it already.
    assert await claim(f"automation:resume:{payload['run']}:{payload['resume_from']}")
    await runner.resume_automation(payload)
    assert (await _runs(ctx, name))[0].status == "Waiting"
    assert (await ctx.get_doc("ToDo", todo.name)).color in (None, "")


@pytest.mark.asyncio
async def test_a_run_whose_log_was_purged_still_goes_on(ctx):
    name, todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    [run] = await _runs(ctx, name)
    await ctx.db.delete("AutomationRunStep", {"parent_name": run.name})
    await ctx.db.delete("AutomationRun", {"name": run.name})
    await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Success"
    assert [s.status for s in run.steps] == ["Success", "Success", "Success"]
    assert (await ctx.get_doc("ToDo", todo.name)).color == "#ff0000"


@pytest.mark.asyncio
async def test_two_waits_park_twice(ctx):
    name, todo = await _waiting(
        ctx,
        [
            _step("core.wait", amount=5, unit="Minutes"),
            _step("core.set_values", values={"priority": "High"}),
            _step("core.wait", amount=1, unit="Days"),
            _step("core.set_values", values={"color": "#ff0000"}),
        ],
    )
    await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Waiting"
    assert [s.status for s in run.steps] == ["Success", "Success", "Waiting"]
    assert (await ctx.get_doc("ToDo", todo.name)).priority == "High"
    await _wait_over(ctx)
    [run] = await _runs(ctx, name)
    assert run.status == "Success"
    assert len(run.steps) == 4


# -- Trial run ------------------------------------------------------------------


async def _counts(ctx) -> dict[str, int]:
    return {
        dt: await ctx.db.count(dt)
        for dt in ("ToDo", "AutomationRun", "NotificationLog", "NotificationDelivery")
    }


@pytest.mark.asyncio
async def test_a_trial_reports_each_step_and_keeps_nothing(ctx):
    from grunt.auth.users import create_user
    from grunt.automation.api import trial_run
    from grunt.db.commit import drain
    from grunt.testkit import sent_tasks

    await create_user("boss@example.com", "Str0ngPass!", "Boss", "Test", None)
    rule = await ctx.new_doc(
        "Notification",
        {
            "ref_doctype": "ToDo",
            "event": "automation",
            "recipients": [{"kind": "User", "user": "boss@example.com"}],
            "channels": [{"channel": "in_app"}],
            "subject_template": "New: {{ doc.description }}",
            "message_template": "",
            "is_enabled": True,
        },
    )
    webhook = await ctx.new_doc(
        "OutgoingWebhook",
        {
            "doctype_name": "ToDo",
            "event": "automation",
            "url": "https://hooks.example.com/{{ doc.name }}",
            "is_enabled": True,
        },
    )
    # Another automation the trial's save would set off.
    other = await _automation(
        ctx, [_step("core.set_values", values={"color": "#00ff00"})], trigger="Updated"
    )
    todo = await ctx.new_doc("ToDo", {"description": "printer", "priority": "Low"})
    name = await _automation(
        ctx,
        [
            _step("core.set_values", values={"priority": "High"}),
            _step("core.create_document", doctype="ToDo", values={"description": "Follow-up"}),
            _step("core.notify", notification=rule.name),
            _step("core.webhook", webhook=webhook.name),
            _step("core.doc_action", action="todo.complete"),
        ],
        is_enabled=False,  # tried before it is turned on
    )
    await _deliver(ctx)
    await drain()  # the kicks of the commits above
    counts = await _counts(ctx)
    before = len(sent_tasks)

    with use_language("en"):
        report = await trial_run(name, todo.name)
    await drain()

    assert report["condition"] == {"holds": True, "error": None}
    assert report["status"] == "Success", report["steps"]
    steps = report["steps"]
    assert [s["status"] for s in steps] == ["Success"] * 4 + ["Skipped"]
    assert {"field": "priority", "before": "Low", "after": "High"} in steps[0]["changes"]
    assert [e["kind"] for e in steps[0]["effects"]] == ["automation"]
    assert other in steps[0]["effects"][0]["text"]
    assert steps[1]["output"]["name"]
    [bell] = steps[2]["effects"]
    assert bell["kind"] == "notification" and "boss@example.com" in bell["text"]
    [hook] = steps[3]["effects"]
    assert hook["kind"] == "webhook"
    assert f"https://hooks.example.com/{todo.name}" in hook["text"]
    assert "Not run in a trial" in steps[4]["message"]

    # Nothing of it is left, and nothing went out.
    assert await _counts(ctx) == counts
    assert (await ctx.get_doc("ToDo", todo.name)).priority == "Low"
    assert await _outbox(ctx) == []
    assert not [m for m in sent_tasks[before:] if m.task_name.endswith("outbox:deliver")]


@pytest.mark.asyncio
async def test_a_trial_does_not_wait_but_checks_the_condition_again(ctx):
    from grunt.automation.trial import run as trial

    todo = await ctx.new_doc("ToDo", {"description": "x"})
    name = await _automation(
        ctx,
        [
            _step("core.wait", amount=1, unit="Days"),
            _step("core.set_values", values={"status": "Closed"}),
            _step("core.wait", amount=1, unit="Hours"),
            _step("core.set_values", values={"color": "#ff0000"}),
        ],
        condition="doc.status == 'Open'",
    )
    await _deliver(ctx)
    with use_language("en"):
        report = await trial(name, todo.name)
    steps = report["steps"]
    assert [s["status"] for s in steps] == ["Success", "Success", "Success", "Skipped"]
    assert steps[0]["message"].startswith("Would wait until")
    assert "no longer hold" in steps[3]["message"]
    assert (await ctx.get_doc("ToDo", todo.name)).status == "Open"


@pytest.mark.asyncio
async def test_a_trial_needs_a_document_unless_scheduled(ctx):
    from grunt.automation.trial import run as trial

    name = await _automation(ctx, [_step("core.set_values", values={"priority": "High"})])
    with use_language("en"), pytest.raises(ApplicationError, match="Choose a document"):
        await trial(name)

    scheduled = await _automation(
        ctx,
        [_step("core.create_document", doctype="ToDo", values={"description": "Weekly"})],
        trigger="Schedule",
        cron="0 9 * * 1",
        ref_doctype=None,
    )
    count = await ctx.db.count("ToDo")
    # On a site SQLAlchemy begins the transaction itself (BEGIN); the tests'
    # in-memory SQLite leaves it to the driver, which begins one only at a
    # write - a SAVEPOINT coming first would commit on its RELEASE. A write
    # first, as a request's own would be (the trial takes it back too).
    await ctx.new_doc("ToDo", {"description": "open the transaction"})
    report = await trial(scheduled)
    assert report["doc_name"] is None
    assert [s["status"] for s in report["steps"]] == ["Success"]
    assert await ctx.db.count("ToDo") == count


@pytest.mark.asyncio
async def test_a_trial_with_a_failing_step_reports_no_effects_of_it(ctx):
    from grunt.automation.trial import run as trial

    todo = await ctx.new_doc("ToDo", {"description": "x"})
    name = await _automation(
        ctx,
        [
            _step("core.set_values", values={"description": ""}),  # required
            _step("core.set_values", values={"color": "#00ff00"}),
        ],
    )
    await _deliver(ctx)
    report = await trial(name, todo.name)
    assert report["status"] == "Failed"
    assert [s["status"] for s in report["steps"]] == ["Failed", "Skipped"]
    assert "changes" not in report["steps"][0]


@pytest.mark.asyncio
async def test_a_trial_skips_a_channel_that_sends_at_once(ctx, monkeypatch):
    from grunt.auth.users import create_user
    from grunt.automation.trial import run as trial
    from grunt.notification import channels as channels_mod
    from grunt.notification.channels import Channel, Outcome

    texts: list[str] = []

    class Sms(Channel):
        name = "sms_trial"
        label = "SMS"

        async def send(self, session, recipient, message, *, delivery):
            texts.append(recipient)  # a gateway call - no rollback takes it back
            return Outcome("Sent")

    monkeypatch.setattr(channels_mod, "_channels", dict(channels_mod._channels))
    channels_mod.register_channel(Sms)
    await create_user("boss@example.com", "Str0ngPass!", "Boss", "Test", None)
    rule = await ctx.new_doc(
        "Notification",
        {
            "ref_doctype": "ToDo",
            "event": "automation",
            "recipients": [{"kind": "User", "user": "boss@example.com"}],
            "channels": [{"channel": "sms_trial"}, {"channel": "in_app"}],
            "subject_template": "New: {{ doc.description }}",
            "message_template": "",
            "is_enabled": True,
        },
    )
    todo = await ctx.new_doc("ToDo", {"description": "printer"})
    name = await _automation(ctx, [_step("core.notify", notification=rule.name)])
    await _deliver(ctx)

    with use_language("en"):
        report = await trial(name, todo.name)
    assert texts == []
    effects = {e["text"].rsplit("(", 1)[1]: e for e in report["steps"][0]["effects"]}
    assert effects["SMS)"]["status"] == "Skipped"
    assert "Not sent in a trial" in effects["SMS)"]["reason"]
    assert effects["In the system)"]["status"] == "Sent"


@pytest.mark.asyncio
async def test_a_run_going_on_is_not_cancelled(ctx):
    name, _todo = await _waiting(ctx, _WAIT_THEN_COLOR)
    [run] = await _runs(ctx, name)
    # A resume took it (Waiting -> Running) and has not committed yet.
    await ctx.db.set_value("AutomationRun", run.name, "status", "Running")
    assert not await runner.cancel_run(run.name, "admin@example.com")
    assert (await ctx.get_doc("AutomationRun", run.name)).status == "Running"
