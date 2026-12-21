"""Security headers middleware.

The Content-Security-Policy is a small default every page can live with, plus
the directives a site adds in System Settings (``csp_directives``): an extra
origin for a map tile or analytics host, or a stricter ``script-src``. With
``csp_report_only`` the site's policy is only reported
(``Content-Security-Policy-Report-Only``) while the default stays enforced -
to try a policy before it can break a page.
"""

import re
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from grunt.i18n import _
from grunt.log import log
lazy from grunt.db import cached
lazy from grunt.db.write_intent import write_intent
lazy from grunt.local import system_context
lazy from grunt.site.manager import current_site, site_manager

# A year; sent over HTTPS only (a plain-HTTP response can't pin anything).
HSTS = "max-age=31536000"

# What every page may safely forbid without knowing its scripts and styles:
# no plugins, no <base> hijacking; framing follows X-Frame-Options.
DEFAULT_CSP = {"object-src": "'none'", "base-uri": "'self'"}

CSP_DIRECTIVES = frozenset({
    "default-src", "script-src", "script-src-elem", "script-src-attr",
    "style-src", "style-src-elem", "style-src-attr", "img-src", "font-src",
    "connect-src", "media-src", "object-src", "frame-src", "child-src",
    "worker-src", "manifest-src", "fenced-frame-src", "form-action", "base-uri",
    "sandbox", "upgrade-insecure-requests", "report-uri", "report-to",
    "require-trusted-types-for", "trusted-types",
})  # fmt: skip

# Set per response from X-Frame-Options, so not the site's to change.
_PER_RESPONSE = frozenset({"frame-ancestors"})

# A quoted keyword, nonce or hash ('self', 'nonce-…', 'sha256-…'), or a host,
# scheme or URL - nothing that could end the directive or the header.
_SOURCE = re.compile(r"'[A-Za-z0-9+/=_-]+'|[^\s;,'\"]+")

# How long a site's policy is trusted without a document write in between.
_TTL_SECONDS = 60
_policies: dict[str, tuple[int, float, dict[str, str], bool]] = {}


def parse_directives(text: str | None) -> dict[str, str]:
    """``name source…`` pairs, one per line or ``;``-separated -> ``{name: sources}``.

    Raises ValueError (its message for the settings form) on an unknown
    directive, ``frame-ancestors`` or a source the header can't carry.
    """
    found: dict[str, str] = {}
    for part in re.split(r"[;\n]", text or ""):
        name, *sources = part.split() or [""]
        if not name:
            continue
        name = name.lower()
        if name in _PER_RESPONSE:
            raise ValueError(
                _("“%(name)s” follows X-Frame-Options and cannot be set here") % {"name": name}
            )
        if name not in CSP_DIRECTIVES:
            raise ValueError(_("Unknown CSP directive “%(name)s”") % {"name": name})
        for source in sources:
            if not _SOURCE.fullmatch(source):
                raise ValueError(
                    _("“%(source)s” is not a valid source in %(name)s")
                    % {"source": source, "name": name}
                )
        found[name] = " ".join(sources)
    return found


def build_policy(ancestors: str, extra: dict[str, str] | None = None) -> str:
    """The header value: the default, the site's directives over it, framing last."""
    directives = {**DEFAULT_CSP, **(extra or {}), "frame-ancestors": ancestors}
    return "; ".join(f"{name} {value}".strip() for name, value in directives.items())


async def site_policy() -> tuple[dict[str, str], bool]:
    """The current site's extra directives and whether they are report-only.

    Kept per process until a document write drops the cached settings (here
    or, through the cache bus, in another process) or for ``_TTL_SECONDS``.
    A policy that can't be read or parsed is left out - the default stays.
    """
    site = current_site.get()
    if not site:
        return {}, False
    generation = cached.generation()
    hit = _policies.get(site)
    if hit and hit[0] == generation and time.monotonic() - hit[1] < _TTL_SECONDS:
        return hit[2], hit[3]
    extra: dict[str, str] = {}
    report_only = False
    try:
        maker = site_manager.get_session_maker(site)
        with write_intent(False):  # the request is done; this only reads
            async with maker() as session, system_context(session, site_manager.get_engine(site)):
                text = await cached.cached_value("SystemSettings", None, "csp_directives")
                report_only = bool(
                    await cached.cached_value("SystemSettings", None, "csp_report_only")
                )
        extra = parse_directives(text)
    except Exception as exc:  # noqa: BLE001 - a header must never fail the response
        log.warning("security.csp_settings_unreadable", site=site, error=str(exc))
        extra, report_only = {}, False
    _policies[site] = (generation, time.monotonic(), extra, report_only)
    return extra, report_only


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        # Defaults only: an endpoint may set its own (e.g. X-Frame-Options:
        # SAMEORIGIN for a file previewed in an <iframe> on the site).
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        frame = headers.setdefault("X-Frame-Options", "DENY")
        ancestors = "'self'" if frame.upper() == "SAMEORIGIN" else "'none'"
        if "content-security-policy" not in headers:
            extra, report_only = await site_policy()
            headers["Content-Security-Policy"] = build_policy(
                ancestors, None if report_only else extra
            )
            if report_only and extra:
                headers["Content-Security-Policy-Report-Only"] = build_policy(ancestors, extra)
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        headers.setdefault("Permissions-Policy", "geolocation=(), microphone=()")
        # Behind a TLS-terminating proxy (the usual prod setup: nginx -> uvicorn)
        # the request reaches the app as plain HTTP, so request.url.scheme is
        # "http" and HSTS would never be sent. Trust X-Forwarded-Proto too - a
        # browser only honours HSTS received over real HTTPS, so emitting it on a
        # genuinely-HTTP response (were the header forged) is simply ignored.
        forwarded_proto = (
            (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        )
        if request.url.scheme == "https" or forwarded_proto == "https":
            headers.setdefault("Strict-Transport-Security", HSTS)
        return response
