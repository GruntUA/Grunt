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
