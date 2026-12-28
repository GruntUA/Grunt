"""Failed sign-ins of the last 15 minutes, per address typed and per IP.

An address counts whether it has an account or not: the answer to a guess must
not tell. The typed address is stored hashed - a password lands in that field
now and then.
"""

import hashlib

from grunt.captcha import registry
from grunt.middleware.rate_limit import FixedWindowCounter

_counter = FixedWindowCounter(15 * 60)


def _identity_key(identity: str) -> str:
    digest = hashlib.sha256(identity.strip().casefold().encode()).hexdigest()
    return f"captcha-fail:{registry.site_name()}:id:{digest}"


def _keys(identity: str | None, ip: str | None) -> list[str]:
    keys = [_identity_key(identity)] if identity else []
    if ip:
        keys.append(f"captcha-fail:{registry.site_name()}:ip:{ip}")
    return keys


async def count(identity: str | None, ip: str | None) -> None:
    for key in _keys(identity, ip):
        await _counter.check(key, 0)


async def reached(identity: str | None, ip: str | None, limit: int) -> bool:
    """Whether the address or the IP has *limit* failures."""
    for key in _keys(identity, ip):
        if await _counter.peek(key) >= limit:
            return True
    return False


async def forget(identity: str | None) -> None:
    """After a sign-in. The IP keeps its count: an own account must not clear
    the way for guessing others."""
    if identity:
        await _counter.clear(_identity_key(identity))
