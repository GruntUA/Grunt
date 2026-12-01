"""The outbox: messages commit with the change, go out after it, failures retry.

Webhooks ride on it - a save no longer waits on the remote server.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from grunt import outbox
from grunt.db.commit import drain
from grunt.metadata.compiler import OUTBOX_TABLE
from grunt.testkit import sent_tasks

DELIVERED: list[dict[str, Any]] = []
FAIL_TIMES = {"n": 0}


async def record(payload: dict[str, Any]) -> None:
    DELIVERED.append(payload)


async def flaky(payload: dict[str, Any]) -> None:
    if FAIL_TIMES["n"] > 0:
        FAIL_TIMES["n"] -= 1
        raise RuntimeError("remote is down")
    DELIVERED.append(payload)


@pytest.fixture(autouse=True)
def _reset():
    DELIVERED.clear()
    FAIL_TIMES["n"] = 0
    yield
    DELIVERED.clear()


async def _rows(session) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in await session.execute(select(OUTBOX_TABLE))]


@pytest.mark.asyncio
async def test_message_commits_with_the_change(ctx):
    session = ctx.db._session()
    await outbox.put(record, {"n": 1})
    await session.rollback()
    assert await _rows(session) == []

    await outbox.put(record, {"n": 2})
    await session.commit()
    [row] = await _rows(session)
    assert row["handler"] == "tests.test_outbox.record"
    assert row["payload"] == {"n": 2}


@pytest.mark.asyncio
async def test_commit_kicks_one_delivery(ctx):
    session = ctx.db._session()
    before = len(sent_tasks)
    await outbox.put(record, {"n": 1})
    await outbox.put(record, {"n": 2})
    await drain()
    assert len(sent_tasks) == before  # nothing before the commit
    await session.commit()
    await drain()
    kicked = [m for m in sent_tasks[before:] if m.task_name.endswith("outbox:deliver")]
    assert len(kicked) == 1


@pytest.mark.asyncio
async def test_delivery_removes_the_message(ctx):
    session = ctx.db._session()
    await outbox.put(record, {"n": 1})
    await outbox.put(record, {"n": 2})
    await session.commit()

    assert await outbox.deliver_due(session) == 2
    assert DELIVERED == [{"n": 1}, {"n": 2}]
    assert await _rows(session) == []


@pytest.mark.asyncio
async def test_failure_is_retried_after_a_backoff(ctx):
    session = ctx.db._session()
    FAIL_TIMES["n"] = 1
    await outbox.put(flaky, {"n": 1})
    await session.commit()

    assert await outbox.deliver_due(session) == 0
    [row] = await _rows(session)
    assert row["attempts"] == 1
    assert row["last_error"] == "remote is down"
    assert row["claimed_until"] is None
    assert row["due_at"] > datetime.now(UTC)

    # not due yet - the next run leaves it
    assert await outbox.deliver_due(session) == 0
    assert DELIVERED == []

    await session.execute(update(OUTBOX_TABLE).values(due_at=datetime.now(UTC)))
    await session.commit()
    assert await outbox.deliver_due(session) == 1
    assert DELIVERED == [{"n": 1}]
    assert await _rows(session) == []


@pytest.mark.asyncio
async def test_given_up_after_max_attempts(ctx):
    session = ctx.db._session()
    FAIL_TIMES["n"] = 1000
    await outbox.put(flaky, {"n": 1})
    await session.commit()
    for _ in range(outbox.MAX_ATTEMPTS):
        await session.execute(update(OUTBOX_TABLE).values(due_at=datetime.now(UTC)))
        await session.commit()
        await outbox.deliver_due(session)
    assert await _rows(session) == []
    assert DELIVERED == []


@pytest.mark.asyncio
async def test_a_claimed_message_is_left_to_its_run(ctx):
    session = ctx.db._session()
    await outbox.put(record, {"n": 1})
    await session.commit()
    future = datetime.now(UTC) + timedelta(minutes=1)
    await session.execute(update(OUTBOX_TABLE).values(claimed_until=future))
    await session.commit()
    assert await outbox.deliver_due(session) == 0

    # a crashed run's claim runs out
    past = datetime.now(UTC) - timedelta(seconds=1)
    await session.execute(update(OUTBOX_TABLE).values(claimed_until=past))
    await session.commit()
    assert await outbox.deliver_due(session) == 1


def test_backoff_grows_and_is_capped():
    assert outbox.backoff(1) == timedelta(seconds=30)
    assert outbox.backoff(2) == timedelta(minutes=1)
    assert outbox.backoff(3) == timedelta(minutes=2)
    assert outbox.backoff(50) == timedelta(hours=6)


def test_handler_must_be_importable():
    async def local(payload):
        pass

    with pytest.raises(ValueError, match="module-level"):
        outbox._path(local)


# Webhooks


@pytest.fixture
async def webhook(ctx):
    await ctx.new_doc(
        "OutgoingWebhook",
        {
            "doctype_name": "ToDo",
            "event": "after_insert",
            "url": "https://hooks.example.com/todo",
            "is_enabled": True,
        },
    )
    await ctx.db._session().commit()


class _Response:
    def __init__(self, status: int) -> None:
        self.status_code = status
        self.text = "ok"


@pytest.fixture
def remote(monkeypatch):
    """A fake remote end: records the requests, answers with ``remote["status"]``.
    ``posts`` - (url, body); ``requests`` - (method, url, body, headers)."""
    import httpx2

    state: dict[str, Any] = {"status": 200, "posts": [], "requests": []}

    class _Client:
        def __init__(self, *a, **kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> None:
            return None

        async def request(self, method, url, content=None, headers=None):
            state["posts"].append((url, content))
            state["requests"].append((method, url, content, headers))
            return _Response(state["status"])

    monkeypatch.setattr(httpx2, "AsyncClient", _Client)
    return state


async def _logs(ctx) -> list[dict[str, Any]]:
    return await ctx.db.get_all("WebhookLog", fields=["success", "status_code"], limit=None)


@pytest.mark.asyncio
async def test_save_does_not_wait_for_the_webhook(ctx, webhook, remote):
    session = ctx.db._session()
    await ctx.new_doc("ToDo", {"description": "ping"})
    assert remote["posts"] == []  # nothing sent inside the transaction
    await session.commit()

    [row] = await _rows(session)
    assert row["handler"] == "grunt.webhook.service.deliver_webhook"

    assert await outbox.deliver_due(session) == 1
    [(url, body)] = remote["posts"]
    assert url == "https://hooks.example.com/todo"
    assert '"after_insert"' in body
    assert await _logs(ctx) == [{"success": True, "status_code": 200}]


@pytest.mark.asyncio
async def test_failed_webhook_is_retried_and_every_attempt_logged(ctx, webhook, remote):
    session = ctx.db._session()
    remote["status"] = 503
    await ctx.new_doc("ToDo", {"description": "ping"})
    await session.commit()

    assert await outbox.deliver_due(session) == 0
    [row] = await _rows(session)
    assert row["attempts"] == 1

    remote["status"] = 200
    await session.execute(update(OUTBOX_TABLE).values(due_at=datetime.now(UTC)))
    await session.commit()
    assert await outbox.deliver_due(session) == 1
    logs = await _logs(ctx)
    assert sorted(log["status_code"] for log in logs) == [200, 503]


@pytest.mark.asyncio
async def test_disabled_webhook_is_skipped(ctx, webhook, remote):
    session = ctx.db._session()
    await ctx.new_doc("ToDo", {"description": "ping"})
    await session.commit()
    name = await ctx.db.get_value("OutgoingWebhook", {"doctype_name": "ToDo"}, "name")
    await ctx.db.set_value("OutgoingWebhook", name, "is_enabled", False)
    await session.commit()

    assert await outbox.deliver_due(session) == 1  # handled - nothing to send
    assert remote["posts"] == []
    assert await _rows(session) == []


async def _webhook(ctx, **values: Any) -> str:
    doc = await ctx.new_doc(
        "OutgoingWebhook",
        {
            "doctype_name": "ToDo",
            "event": "after_insert",
            "url": "https://hooks.example.com/todo",
            "is_enabled": True,
            **values,
        },
    )
    await ctx.db._session().commit()
    return str(doc.name)


async def _send_todo(ctx, description: str = "ping") -> None:
    session = ctx.db._session()
    await ctx.new_doc("ToDo", {"description": description})
    await session.commit()
    await outbox.deliver_due(session)


@pytest.mark.asyncio
async def test_webhook_method_and_url_template(ctx, remote):
    await _webhook(
        ctx,
        request_method="put",
        url="https://hooks.example.com/todo/{{ doc.description }}?e={{ event }}",
    )
    await _send_todo(ctx, "a/b c")
    [(method, url, body, headers)] = remote["requests"]
    assert method == "PUT"
    # A value is one percent-encoded segment - it can't add a path of its own.
    assert url == "https://hooks.example.com/todo/a%2Fb%20c?e=after_insert"
    assert headers["Content-Type"] == "application/json"
    assert json.loads(body)["doc"]["description"] == "a/b c"


@pytest.mark.asyncio
async def test_webhook_payload_fields(ctx, remote):
    await _webhook(ctx, payload_fields=["description"])
    await _send_todo(ctx)
    [(_, _, body, _)] = remote["requests"]
    assert set(json.loads(body)["doc"]) == {"name", "description"}


@pytest.mark.asyncio
async def test_webhook_body_template_signed_as_sent(ctx, remote):
    import hashlib
    import hmac

    await _webhook(
        ctx,
        body_type="Template",
        body_template=(
            '{"text": {{ ("New: " ~ doc.description) | tojson }},'
            ' "at": {{ doc.created_at | tojson }}}'
        ),
        secret="s3cret",
    )
    await _send_todo(ctx, 'say "hi"')
    [(_, _, body, headers)] = remote["requests"]
    assert json.loads(body)["text"] == 'New: say "hi"'
    sig = hmac.new(b"s3cret", body.encode(), hashlib.sha256).hexdigest()
    assert headers["X-Grunt-Signature"] == f"sha256={sig}"


@pytest.mark.asyncio
async def test_webhook_form_body(ctx, remote):
    await _webhook(
        ctx,
        body_type="Template",
        body_template="text={{ doc.description | urlencode }}",
        content_type="application/x-www-form-urlencoded",
    )
    await _send_todo(ctx, "a b")
    [(_, _, body, headers)] = remote["requests"]
    assert body == "text=a%20b"
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"


@pytest.mark.asyncio
async def test_webhook_template_not_json_is_logged_not_sent(ctx, remote):
    await _webhook(ctx, body_type="Template", body_template='{"text": {{ doc.description }}}')
    await _send_todo(ctx, "plain words")
    assert remote["requests"] == []
    [log] = await ctx.db.get_all("WebhookLog", fields=["success", "error"], limit=None)
    assert not log["success"] and "not JSON" in log["error"]


@pytest.mark.asyncio
async def test_webhook_template_runtime_error_keeps_the_write(ctx, remote):
    """``{{ 1 / 0 }}`` used to escape the template error handling and roll back
    the document write that fired the webhook."""
    await _webhook(ctx, url="https://hooks.example.com/todo/{{ 1 / 0 }}")
    await _send_todo(ctx, "still saved")
    assert remote["requests"] == []
    assert await ctx.db.count("ToDo", filters={"description": "still saved"}) == 1
    [log] = await ctx.db.get_all("WebhookLog", fields=["success", "error"], limit=None)
    assert not log["success"] and "division" in log["error"]


@pytest.mark.asyncio
async def test_webhook_validation(ctx):
    from grunt.errors import APIError

    async def refused(**values: Any) -> str:
        with pytest.raises(APIError) as exc:
            await _webhook(ctx, **values)
        assert exc.value.status_code == 422
        return str(exc.value.detail)  # translated - check only what isn't

    assert "end of print statement" in await refused(
        body_type="Template", body_template="{{ doc.x "
    )
    await refused(body_type="Template", body_template="  ")
    assert "nope" in await refused(payload_fields=["description", "nope"])
    await refused(doctype_name=None, event="notification", url="https://x/{{ doc.name }}")
    # The same URL on a document event is fine.
    await _webhook(ctx, url="https://x/{{ doc.name }}", payload_fields=["description", "owner"])


@pytest.mark.asyncio
async def test_test_delivery_sends_the_latest_document(ctx, remote):
    from grunt.webhook.service import webhook_service

    name = await _webhook(ctx)
    await ctx.new_doc("ToDo", {"description": "older"})
    await ctx.new_doc("ToDo", {"description": "latest"})
    result = await webhook_service.test_delivery(ctx.db._session(), name, "admin@example.com")
    assert result["success"]
    [(_, _, body, _)] = remote["requests"]
    payload = json.loads(body)
    assert payload["is_test"] and payload["doc"]["description"] == "latest"


@pytest.mark.asyncio
async def test_a_message_due_later_waits_for_its_time(ctx):
    session = ctx.db._session()
    before = len(sent_tasks)
    later = datetime.now(UTC) + timedelta(hours=1)
    await outbox.put(record, {"n": 1}, due_at=later)
    await session.commit()
    await drain()
    # Nothing to kick a worker for - the minute tick takes it when it is due.
    assert not [m for m in sent_tasks[before:] if m.task_name.endswith("outbox:deliver")]

    assert await outbox.deliver_due(session) == 0
    [row] = await _rows(session)
    due = row["due_at"] if row["due_at"].tzinfo else row["due_at"].replace(tzinfo=UTC)
    assert abs(due - later) < timedelta(seconds=1)

    await session.execute(update(OUTBOX_TABLE).values(due_at=datetime.now(UTC)))
    await session.commit()
    assert await outbox.deliver_due(session) == 1
    assert DELIVERED == [{"n": 1}]


@pytest.mark.asyncio
async def test_a_due_at_in_the_past_is_due_now(ctx):
    session = ctx.db._session()
    await outbox.put(record, {"n": 1}, due_at=datetime.now(UTC) - timedelta(days=1))
    await session.commit()
    assert await outbox.deliver_due(session) == 1


@pytest.mark.asyncio
async def test_drop_takes_back_matching_messages(ctx):
    session = ctx.db._session()
    await outbox.put(record, {"n": 1}, due_at=datetime.now(UTC) + timedelta(days=1))
    await outbox.put(record, {"n": 2}, due_at=datetime.now(UTC) + timedelta(days=1))
    await outbox.put(flaky, {"n": 1})
    await session.commit()
    assert await outbox.drop(record, lambda p: p.get("n") == 1) == 1
    await session.commit()
    left = sorted((r["handler"].rsplit(".", 1)[1], r["payload"]["n"]) for r in await _rows(session))
    assert left == [("flaky", 1), ("record", 2)]
