"""Dropping a whole site's caches - after a migration rewrote rows under them."""

lazy from grunt.config import settings
lazy from grunt.utils.redis import connect

#: Redis key patterns of the site's cached documents and lists.
_PATTERNS = ("doccache:{site}:*", "qcache:{site}:*")


async def drop_site_caches(site: str) -> int:
    """Drop *site*'s cached documents and lists in Redis. Returns the keys
    dropped. A process's memory layer outlives this until its TTL - restart the
    processes after a migration."""
    if not settings.redis_url:
        return 0
    r = connect()
    dropped = 0
    try:
        for pattern in _PATTERNS:
            keys = [k async for k in r.scan_iter(match=pattern.format(site=site))]
            for i in range(0, len(keys), 500):
                dropped += await r.delete(*keys[i : i + 500])
    finally:
        await r.aclose()
    return dropped
