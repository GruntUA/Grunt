"""``ApiKey.last_used_at``: written at most once a minute per key, and a busy
write lock never fails the request it authenticates."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import OperationalError

import grunt
from grunt.auth import api_key_service as svc


async def _key(ctx) -> tuple[str, str]:
    """A fresh active key of a fresh user: (the full key, the ApiKey name)."""
    user = await ctx.new_doc(
        "User",
        {
            "name": "agent@example.com",
            "email": "agent@example.com",
            "first_name": "A",
            "last_name": "K",
        },
    )
    full_key, prefix, key_hash = svc.generate_api_key()
    key = await ctx.new_doc(
        "ApiKey",
        {
            "label": "agent",
            "user_id": user["name"],
            "key_prefix": prefix,
            "key_hash": key_hash,
            "is_active": True,
        },
    )
    await ctx.db._session().commit()
    return full_key, key["name"]


async def _last_used(ctx, name: str) -> datetime | None:
    return svc._as_utc(await ctx.db.get_value("ApiKey", name, "last_used_at"))


@pytest.mark.asyncio
async def test_written_once_a_minute(ctx, db_session):
    full_key, name = await _key(ctx)

    assert await svc.authenticate_api_key(full_key, db_session) is not None
    await db_session.commit()
    first = await _last_used(ctx, name)
    assert first is not None

    assert await svc.authenticate_api_key(full_key, db_session) is not None
    await db_session.commit()
    assert await _last_used(ctx, name) == first  # within the minute: no write

    earlier = datetime.now(UTC) - timedelta(minutes=2)
    await ctx.db.set_value("ApiKey", name, "last_used_at", earlier)
    await ctx.db._session().commit()
    assert await svc.authenticate_api_key(full_key, db_session) is not None
    await db_session.commit()
    latest = await _last_used(ctx, name)
    assert latest is not None and latest > earlier + timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_busy_write_lock_does_not_fail_the_request(ctx, db_session, monkeypatch):
    full_key, name = await _key(ctx)

    async def locked(*_args, **_kwargs):
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr(grunt.db, "set_value", locked)
    assert await svc.authenticate_api_key(full_key, db_session) is not None
    assert await _last_used(ctx, name) is None  # the next use writes it
