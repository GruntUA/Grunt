"""Changing an account's email with confirmation (#357, stage 5): the link goes
to the new address, the old one is told, and an address is one account
whatever its case."""

import importlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from grunt.auth.addresses import user_for_address
from grunt.email.service import email_service
from grunt.metadata.compiler import get_table_name

M = "/api/v1/method/grunt.auth.user_api"
ADMIN = "admin@grunt.example.com"
OLD = "ivan@example.com"
NEW = "ivan.new@example.com"
PASSWORD = "Str0ngPass-1"

migration: Any = importlib.import_module("grunt.db.migrations.versions.0032_user_email_case")


@pytest.fixture
def mails(monkeypatch) -> list[dict[str, Any]]:
    """Letters queued by the test (``to``, ``subject``, ``body``…)."""
    sent: list[dict[str, Any]] = []

    async def _capture(**kw):
        sent.append(kw)
        return "q"

    monkeypatch.setattr(email_service, "queue_email", _capture)
    return sent


async def _register(client, email: str, full_name: str = "Ivan Petrenko") -> None:
    r = await client.post(
        f"{M}.register_full_name_api",
        json={"email": email, "password": PASSWORD, "full_name": full_name},
    )
    assert r.status_code == 200, r.text


async def _login(client, email: str, password: str = PASSWORD) -> dict[str, str]:
    r = await client.post(f"{M}.login_api", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


@pytest.fixture
async def admin(client) -> dict[str, str]:
    """The first account - a System Manager."""
    await _register(client, ADMIN, "Admin User")
    return await _login(client, ADMIN)


@pytest.fixture
async def ivan(client, admin) -> dict[str, str]:
    """Ivan, an ordinary user, signed in."""
    await _register(client, OLD)
    return await _login(client, OLD)


def _token(mails: list[dict[str, Any]], to: str) -> str:
    """The token of the last confirmation letter queued to *to*."""
    for mail in reversed(mails):
        if mail["to"] == to:
            found = re.search(r"/confirm-email\?token=([0-9a-f]+)", mail["body"])
            assert found, mail["body"]
            return found.group(1)
    raise AssertionError(f"no letter to {to}: {[m['to'] for m in mails]}")


async def _whoami(client, headers) -> dict[str, Any]:
    r = await client.post(f"{M}.whoami", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _request(client, headers, **args):
    return await client.post(f"{M}.request_email_change_api", json=args, headers=headers)


async def _confirm(client, token: str):
    return await client.post(f"{M}.confirm_email_change_api", json={"token": token})


def _error(r) -> str:
    return r.json()["error"]["message"]


@pytest.mark.asyncio
async def test_change_goes_through_the_new_address(client, ivan, mails):
    me = await _whoami(client, ivan)

    r = await _request(client, ivan, new_email=" Ivan.New@Example.com ", current_password=PASSWORD)
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"pending_email": NEW}
    # Only the new address is written to; nothing changes yet.
    assert [m["to"] for m in mails] == [NEW]
    pending = await _whoami(client, ivan)
    assert (pending["email"], pending["pending_email"]) == (OLD, NEW)

    token = _token(mails, NEW)
    mails.clear()
    r = await _confirm(client, token)  # no sign-in: the link may open anywhere
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"email": NEW}

    # The old address is told; the id did not change.
    assert [m["to"] for m in mails] == [OLD]
    assert NEW in mails[0]["body"]
    after = await _whoami(client, await _login(client, NEW))
    assert (after["id"], after["email"], after["pending_email"]) == (me["id"], NEW, None)
    r = await client.post(f"{M}.login_api", json={"email": OLD, "password": PASSWORD})
    assert r.status_code == 401

    # The link works once.
    r = await _confirm(client, token)
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_own_change_needs_the_current_password(client, ivan, mails):
    r = await _request(client, ivan, new_email=NEW)
    assert r.status_code == 403, r.text
    r = await _request(client, ivan, new_email=NEW, current_password="wrong")
    assert r.status_code == 403, r.text
    assert not mails


@pytest.mark.asyncio
async def test_only_a_user_manager_changes_someone_elses(client, ivan, admin, mails):
    admin_id = (await _whoami(client, admin))["id"]
    r = await _request(client, ivan, new_email=NEW, user_id=admin_id, current_password=PASSWORD)
    assert r.status_code == 403, r.text

    ivan_id = (await _whoami(client, ivan))["id"]
    r = await _request(client, admin, new_email=NEW, user_id=ivan_id)
    assert r.status_code == 200, r.text
    # Still confirmed by whoever reads the new mailbox.
    assert (await _whoami(client, ivan))["email"] == OLD
    assert (await _confirm(client, _token(mails, NEW))).status_code == 200


@pytest.mark.asyncio
async def test_an_address_is_one_account_whatever_its_case(client, ivan, mails):
    # Stored normalized, found in any case.
    await _register(client, "Olena.K@Example.COM", "Olena K")
    olena = await _login(client, "olena.k@example.com")
    assert (await _whoami(client, olena))["email"] == "olena.k@example.com"
    assert await _login(client, "OLENA.K@example.com")

    r = await client.post(
        f"{M}.register_full_name_api",
        json={"email": "OLENA.k@example.com", "password": PASSWORD, "full_name": "Copy"},
    )
    assert r.status_code == 409, r.text

    r = await _request(client, ivan, new_email="Olena.K@example.com", current_password=PASSWORD)
    assert r.status_code == 409, r.text
    r = await _request(client, ivan, new_email="IVAN@example.com", current_password=PASSWORD)
    assert r.status_code == 422, r.text
    r = await _request(client, ivan, new_email="not-an-address", current_password=PASSWORD)
    assert r.status_code == 422, r.text
    assert not mails


@pytest.mark.asyncio
async def test_address_taken_while_the_link_was_in_the_mail(client, ivan, mails):
    assert (
        await _request(client, ivan, new_email=NEW, current_password=PASSWORD)
    ).status_code == 200
    await _register(client, NEW, "Faster One")
    r = await _confirm(client, _token(mails, NEW))
    assert r.status_code == 409, r.text
    assert (await _whoami(client, ivan))["email"] == OLD


@pytest.mark.asyncio
async def test_new_request_or_cancel_voids_the_link(client, ivan, mails):
    assert (
        await _request(client, ivan, new_email=NEW, current_password=PASSWORD)
    ).status_code == 200
    first = _token(mails, NEW)
    other = "ivan.other@example.com"
    assert (
        await _request(client, ivan, new_email=other, current_password=PASSWORD)
    ).status_code == 200
    assert (await _confirm(client, first)).status_code == 422

    r = await client.post(f"{M}.cancel_email_change_api", json={}, headers=ivan)
    assert r.status_code == 200, r.text
    assert (await _whoami(client, ivan))["pending_email"] is None
    assert (await _confirm(client, _token(mails, other))).status_code == 422


@pytest.mark.asyncio
async def test_expired_link(client, ctx, ivan, mails):
    assert (
        await _request(client, ivan, new_email=NEW, current_password=PASSWORD)
    ).status_code == 200
    me = await _whoami(client, ivan)
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        await ctx.db.set_value(
            "User", me["id"], "email_change_expires_at", datetime.now(UTC) - timedelta(minutes=1)
        )
        await ctx.db._session().commit()
    r = await _confirm(client, _token(mails, NEW))
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    assert (await _whoami(client, ivan))["pending_email"] is None


@pytest.mark.asyncio
async def test_own_form_cannot_change_the_email(client, ivan):
    me = await _whoami(client, ivan)
    r = await client.put(f"/api/v1/docs/User/{me['id']}", json={"email": NEW}, headers=ivan)
    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_manager_edit_tells_the_old_address_and_voids_its_links(
    client, ctx, ivan, admin, mails
):
    me = await _whoami(client, ivan)
    r = await client.post(f"{M}.forgot_password_api", json={"email": OLD})
    assert r.status_code == 200, r.text
    mails.clear()

    r = await client.put(f"/api/v1/docs/User/{me['id']}", json={"email": NEW}, headers=admin)
    assert r.status_code == 200, r.text
    assert [m["to"] for m in mails] == [OLD]
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        assert await ctx.db.get_value("User", me["id"], "reset_token") is None
        assert await user_for_address("IVAN.NEW@example.com") == me["id"]


@pytest.mark.asyncio
async def test_migration_lowercases_stored_addresses(ctx, db_session):
    table = get_table_name("auth", "User")
    users = sa.table(
        table,
        *(sa.column(c) for c in ("name", "email", "first_name", "last_name", "owner")),
    )
    rows = [
        ("u1", "Mixed@Example.com"),
        ("u2", "twin@example.com"),
        ("u3", "TWIN@example.com"),
        ("u4", "plain@example.com"),
    ]
    await db_session.execute(
        sa.insert(users),
        [
            {"name": n, "email": e, "first_name": "A", "last_name": "B", "owner": "system"}
            for n, e in rows
        ],
    )

    def _upgrade(conn):
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()

    conn = await db_session.connection()
    await conn.run_sync(_upgrade)
    await conn.run_sync(_upgrade)  # again: nothing left to do
    stored = dict((await db_session.execute(sa.select(users.c.name, users.c.email))).tuples().all())
    assert stored["u1"] == "mixed@example.com"
    # Two accounts in different case: an administrator decides.
    assert (stored["u2"], stored["u3"]) == ("twin@example.com", "TWIN@example.com")
    assert stored["u4"] == "plain@example.com"


@pytest.mark.asyncio
async def test_a_letter_not_queued_fails_the_request_and_keeps_the_old_link(
    client, ivan, mails, monkeypatch
):
    assert (
        await _request(client, ivan, new_email=NEW, current_password=PASSWORD)
    ).status_code == 200
    first = _token(mails, NEW)

    async def _broken(**kw):
        return ""  # what queue_email returns when the insert fails

    monkeypatch.setattr(email_service, "queue_email", _broken)
    r = await _request(client, ivan, new_email="other@example.com", current_password=PASSWORD)
    assert r.status_code >= 400, r.text
    assert (await _whoami(client, ivan))["pending_email"] == NEW
    assert (await _confirm(client, first)).status_code == 200
