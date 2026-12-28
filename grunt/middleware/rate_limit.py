"""Per-user/per-role rate limiting middleware.

Tiers (configurable via settings):
  System Manager - unlimited
  authenticated user - settings.rate_limit_user  (default 200 req/min)
  anonymous (IP) - settings.rate_limit_anon  (default 30 req/min)
  anonymous website page views (IP) - settings.rate_limit_pages  (default 300 req/min)
  public form submissions (IP) - settings.rate_limit_forms  (default 10 req/min)

Algorithm: fixed-window per 60-second bucket.
Storage:   Redis when configured (INCR per key and window - the limit holds
           across every web worker); otherwise, or while Redis is down, an
           in-process dict.

JWT is decoded lightly - only to extract email + roles claims.
The signature IS verified (same secret_key) so the tier cannot be spoofed.
"""

import asyncio
import time
from collections import defaultdict
from html import escape
from typing import Any

import jwt
from fastapi import status
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from grunt.auth.doctypes.UserSession.user_session import client_ip
from grunt.config import settings
from grunt.errors import error_body
from grunt.i18n import _
from grunt.log import log
from grunt.site.env import secret_key
from grunt.utils.redis import shared

# Memory fallback: sweep expired windows once this many keys pile up.
_SWEEP_AT = 10_000

# Paths that are always exempt from rate limiting (public assets, health checks)
_EXEMPT_PREFIXES = ("/assets/", "/api/docs", "/api/redoc", "/openapi.json", "/health")

# Strict per-IP overrides for sensitive auth endpoints (limit/minute).
# These apply before the standard per-user/per-tier logic.
_AUTH_STRICT_PATHS: dict[str, int] = {
    "/api/v1/method/grunt.auth.user_api.login_api": 20,
    "/api/v1/method/grunt.auth.user_api.register_full_name_api": 10,
    "/api/v1/method/grunt.auth.user_api.forgot_password_api": 5,
    "/api/v1/method/grunt.auth.user_api.reset_password_api": 10,
    # Second factor / one-time codes: short and guessable, keep them slow.
    "/api/v1/method/grunt.auth.user_api.mfa_login_api": 10,
    "/api/v1/method/grunt.auth.user_api.mfa_enroll_complete": 10,
    "/api/v1/method/grunt.auth.user_api.register": 10,
    # Mails a code to any address typed in.
    "/api/v1/auth/email/begin": 5,
}

# /api/v1/auth/{method}/begin|complete|enroll/* - per-IP limit/minute.
_AUTH_METHODS_PREFIX = "/api/v1/auth/"
_AUTH_METHODS_LIMIT = 20

_PUBLIC_FILE_PREFIX = "/api/v1/files/"
_FILE_CONTENT_PATH = "/api/v1/method/grunt.storage.doctypes.File.file.get_content"

# Per-IP limits (requests/minute) that apps set for their own paths through
# ``rate_limits`` in hooks.py - a bucket of its own instead of the user /
# anonymous tier (e.g. a guest proxy a browser library calls dozens of times).
_PATH_LIMITS: dict[str, int] = {}


def register_path_limit(path: str, limit: int) -> None:
    """Give *path* its own per-IP limit/minute (the ``rate_limits`` hook).

    A path ending in ``*`` is a prefix: every path under it shares one per-IP
    bucket (an app's public API - ``/api/v1/app/opendata/opendata/*``). An exact
    path wins over a prefix, a longer prefix over a shorter one.
    """
    _PATH_LIMITS[path] = int(limit)


def _path_limit(path: str) -> tuple[str, int] | None:
    """``(bucket, limit)`` an app set for *path*, exactly or by prefix."""
    if (limit := _PATH_LIMITS.get(path)) is not None:
        return path, limit
    prefixes = [k for k in _PATH_LIMITS if k.endswith("*") and path.startswith(k[:-1])]
    if not prefixes:
        return None
    longest = max(prefixes, key=len)
    return longest, _PATH_LIMITS[longest]


def _is_file_content_request(request: Request) -> bool:
    """File downloads (signed private files and public ones alike).

    Public website images carry no signature, and an unsigned request for a
    private file is refused by get_content anyway - so the bucket keys on the
    path; guessing random file ids at this rate is not a practical attack.
    ``/api/v1/files/<id>.<ext>`` - a public file by its extension (PDF and
    Office previews on website pages) - counts the same.
    """
    path = request.url.path
    return path == _FILE_CONTENT_PATH or path.startswith(_PUBLIC_FILE_PREFIX)


def _is_page_view(path: str, method: str) -> bool:
    """A website page (or the SPA shell) - not the API.

    Readers behind one address (an office NAT, a mobile carrier's CGNAT) share
    the bucket, so it is far wider than the API's anonymous one.
    """
    return method in ("GET", "HEAD") and not path.startswith("/api/")


def _too_many_requests(path: str, reset_in: int, headers: dict[str, str]) -> Response:
    """429 as JSON for the API, as a plain page for a browser on the website."""
    message = _("Too many requests. Try again later.")
    headers = {"Retry-After": str(reset_in), **headers}
    if path.startswith("/api/"):
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content=error_body("RATE_LIMIT_EXCEEDED", message),
            headers=headers,
        )
    body = f'<!DOCTYPE html><meta charset="utf-8"><title>429</title><p>{escape(message)}</p>'
    return HTMLResponse(body, status_code=status.HTTP_429_TOO_MANY_REQUESTS, headers=headers)


def _is_form_submit(path: str, method: str) -> bool:
    """A POST to a website page - a public form (CMS web form, an app's own
    form). Open to anonymous traffic by design, so it gets its own tighter
    bucket rather than the general anonymous one."""
    return method == "POST" and not path.startswith("/api/")


class _Window:
    """Single fixed-window counter for one key."""

    __slots__ = ("count", "reset_at")

    def __init__(self, reset_at: float) -> None:
        self.count = 0
        self.reset_at = reset_at


class FixedWindowCounter:
    """Requests per key in fixed windows - in Redis when configured (shared by
    every web worker), else in this process. The middleware's tiers use one;
    code with a limit of its own (an API server script) another."""

    def __init__(self, window_seconds: int = 60) -> None:
        self._window = window_seconds
        # {key: _Window}
        self._counters: dict[str, _Window] = defaultdict(lambda: _Window(0.0))
        self._lock = asyncio.Lock()

    async def check(self, key: str, limit: int) -> tuple[bool, int, int]:
        """Check and increment counter.

        Returns:
            (allowed, remaining, reset_in_seconds)
        """
        r = shared.get()
        if r is not None:
            now = time.time()
            window = int(now // self._window)
            redis_key = f"rl:{key}:{window}"
            try:
                async with r.pipeline(transaction=True) as pipe:
                    pipe.incr(redis_key)
                    pipe.expire(redis_key, self._window)
                    count, _ = await pipe.execute()
            except Exception as exc:
                shared.failed("rate_limit.redis_failed", exc)
            else:
                reset_in = max(0, int((window + 1) * self._window - now))
                return count <= limit, max(0, limit - count), reset_in

        now = time.monotonic()
        if len(self._counters) > _SWEEP_AT:
            await self._cleanup()
        async with self._lock:
            win = self._counters[key]
            if now >= win.reset_at:
                win.count = 0
                win.reset_at = now + self._window
            win.count += 1
            allowed = win.count <= limit
            remaining = max(0, limit - win.count)
            reset_in = max(0, int(win.reset_at - now))
        return allowed, remaining, reset_in

    async def peek(self, key: str) -> int:
        """The count in the current window, without adding to it."""
        r = shared.get()
        if r is not None:
            try:
                return int(await r.get(f"rl:{key}:{int(time.time() // self._window)}") or 0)
            except Exception as exc:
                shared.failed("rate_limit.redis_failed", exc)
        async with self._lock:
            win = self._counters.get(key)
            return win.count if win and time.monotonic() < win.reset_at else 0

    async def clear(self, key: str) -> None:
        """Start the current window over."""
        r = shared.get()
        if r is not None:
            try:
                await r.delete(f"rl:{key}:{int(time.time() // self._window)}")
            except Exception as exc:
                shared.failed("rate_limit.redis_failed", exc)
        async with self._lock:
            self._counters.pop(key, None)

    async def _cleanup(self) -> None:
        """Evict stale windows (called periodically; best-effort)."""
        now = time.monotonic()
        async with self._lock:
            stale = [k for k, w in self._counters.items() if now > w.reset_at + self._window]
            for k in stale:
                del self._counters[k]


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-user / per-IP rate limiting with three tiers.

    Configuration via settings:
        rate_limit_user - max requests per minute for authenticated users
        rate_limit_anon - max requests per minute for anonymous (IP-based) API calls
        rate_limit_pages - the same for anonymous website page views
        rate_limit_enabled - set False to disable entirely
    """

    def __init__(self, app: Any, window_seconds: int = 60) -> None:
        super().__init__(app)
        self._counter = FixedWindowCounter(window_seconds)

    # Core logic

    def _decode_token(self, authorization: str | None) -> dict | None:
        """Decode JWT bearer token and return payload, or None on any failure."""
        if not authorization or not authorization.startswith("Bearer "):
            return None
        token = authorization[7:]
        try:
            return jwt.decode(
                token,
                secret_key(),
                algorithms=[settings.algorithm],
                options={"verify_exp": False},  # expiry enforced by auth layer
            )
        except jwt.PyJWTError:
            return None

    async def _check(self, key: str, limit: int) -> tuple[bool, int, int]:
        return await self._counter.check(key, limit)

    def _client_ip(self, request: Request) -> str:
        return client_ip(request) or "unknown"

    # Middleware dispatch

    async def dispatch(self, request: Request, call_next) -> Response:
        # Feature flag
        if not getattr(settings, "rate_limit_enabled", True):
            return await call_next(request)

        # Exempt paths
        path = request.url.path
        if any(path.startswith(p) for p in _EXEMPT_PREFIXES):
            return await call_next(request)

        # Strict IP-based limits for sensitive auth paths (regardless of user tier)
        strict_limit = _AUTH_STRICT_PATHS.get(path)
        if (
            strict_limit is None
            and request.method == "POST"
            and path.startswith(_AUTH_METHODS_PREFIX)
        ):
            # Pluggable sign-in methods (email code, passkey, ...): one bucket each.
            strict_limit = _AUTH_METHODS_LIMIT
        if strict_limit is not None:
            ip = self._client_ip(request)
            strict_key = f"auth:{path}:{ip}"
            allowed, remaining, reset_in = await self._check(strict_key, strict_limit)
            if not allowed:
                log.warning("rate_limit.auth_exceeded", path=path, ip=ip)
                return _too_many_requests(path, reset_in, {})

        # A limit an app set for this very path: its own per-IP bucket
        app_limit = _path_limit(path)
        if app_limit is not None:
            bucket, path_limit = app_limit
            ip = self._client_ip(request)
            allowed, remaining, reset_in = await self._check(f"path:{bucket}:{ip}", path_limit)
            if not allowed:
                log.warning("rate_limit.path_exceeded", path=path, ip=ip, limit=path_limit)
                return _too_many_requests(path, reset_in, {})
            return await call_next(request)

        # Strict IP-based limit for public form submissions
        if _is_form_submit(path, request.method):
            form_limit = getattr(settings, "rate_limit_forms", 10)
            ip = self._client_ip(request)
            form_key = f"form:{path}:{ip}"
            allowed, remaining, reset_in = await self._check(form_key, form_limit)
            if not allowed:
                log.warning("rate_limit.form_exceeded", path=path, ip=ip)
                return _too_many_requests(path, reset_in, {})

        # Decode JWT (optional - does not affect auth, only rate limit tier)
        payload = self._decode_token(request.headers.get("authorization"))

        if not payload and _is_file_content_request(request):
            # <img> / links carry no Authorization header: a grid of previews
            # (or a public page's pictures) would drain the anonymous budget in
            # one page view. File downloads get their own, more generous bucket.
            limit = getattr(settings, "rate_limit_files", 600)
            key = f"files:{self._client_ip(request)}"
        elif payload:
            is_system_manager = "System Manager" in (payload.get("roles") or [])
            email: str = payload.get("sub") or payload.get("email") or "unknown"

            # System Manager: unlimited
            if is_system_manager:
                return await call_next(request)

            limit: int = getattr(settings, "rate_limit_user", 200)
            key = f"user:{email}"
        elif _is_page_view(path, request.method):
            limit = getattr(settings, "rate_limit_pages", 300)
            key = f"pages:{self._client_ip(request)}"
        else:
            limit = getattr(settings, "rate_limit_anon", 30)
            key = f"ip:{self._client_ip(request)}"

        allowed, remaining, reset_in = await self._check(key, limit)

        if not allowed:
            if payload:
                # For the access log only: refused before authentication, but the
                # token's signature is verified.
                request.state.user_id = payload.get("uid")
            log.warning(
                "rate_limit.exceeded",
                key=key,
                limit=limit,
                path=path,
            )
            return _too_many_requests(
                path,
                reset_in,
                {
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset_in),
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(reset_in)
        return response
