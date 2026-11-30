"""grunt.claims - work done once even when two runs reach it."""

from datetime import UTC, datetime, timedelta

import pytest

from grunt import claims


@pytest.mark.asyncio
async def test_claim_once_and_prune(ctx):
    assert await claims.claim("test:a")
    assert not await claims.claim("test:a")
    assert await claims.claim("test:b")

    assert await claims.prune(datetime.now(UTC) + claims.KEEP + timedelta(minutes=1)) >= 2
    assert await claims.claim("test:a")  # pruned - free again


@pytest.mark.asyncio
async def test_release_and_long_keys(ctx):
    assert await claims.claim("test:c")
    await claims.release("test:c")
    assert await claims.claim("test:c")  # released - a later run may claim it

    prefix = "x" * 300
    assert await claims.claim(prefix + ":2026-12-01")
    assert await claims.claim(prefix + ":2026-12-02")  # no truncation collision
