"""SecurityHeadersMiddleware sets defaults — an endpoint's own header wins."""

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from grunt.middleware import security
from grunt.middleware.security import SecurityHeadersMiddleware

# Taken before conftest's autouse fixture swaps it for the default policy.
_site_policy = security.site_policy


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/plain")
    async def plain() -> dict:
        return {}

    @app.get("/framed")
    async def framed() -> Response:
        return Response("x", headers={"X-Frame-Options": "SAMEORIGIN"})

    return TestClient(app)


def test_defaults_applied() -> None:
    headers = _client().get("/plain").headers
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"


def test_endpoint_header_not_overwritten() -> None:
    headers = _client().get("/framed").headers
    assert headers["x-frame-options"] == "SAMEORIGIN"
    assert headers["x-content-type-options"] == "nosniff"


def test_csp_follows_frame_options() -> None:
    client = _client()
    assert "frame-ancestors 'none'" in client.get("/plain").headers["content-security-policy"]
    framed = client.get("/framed").headers["content-security-policy"]
    assert "frame-ancestors 'self'" in framed
    assert "object-src 'none'" in framed


def test_hsts_only_over_https() -> None:
    assert "strict-transport-security" not in _client().get("/plain").headers
    https = TestClient(_client().app, base_url="https://testserver")
    assert https.get("/plain").headers["strict-transport-security"].startswith("max-age=")


def test_hsts_sent_behind_tls_terminating_proxy() -> None:
    # nginx -> uvicorn: the request is plain HTTP but X-Forwarded-Proto says https.
    resp = _client().get("/plain", headers={"x-forwarded-proto": "https"})
    assert resp.headers["strict-transport-security"].startswith("max-age=")


def test_hsts_absent_when_forwarded_proto_is_http() -> None:
    resp = _client().get("/plain", headers={"x-forwarded-proto": "http"})
    assert "strict-transport-security" not in resp.headers


# Content-Security-Policy from System Settings (#479)


def test_parse_directives_merges_over_the_default() -> None:
    extra = security.parse_directives(
        "img-src 'self' data: https://tile.example.org\nconnect-src 'self'; object-src 'self'"
    )
    assert extra == {
        "img-src": "'self' data: https://tile.example.org",
        "connect-src": "'self'",
        "object-src": "'self'",
    }
    policy = security.build_policy("'none'", extra)
    assert policy == (
        "object-src 'self'; base-uri 'self'; img-src 'self' data: https://tile.example.org; "
        "connect-src 'self'; frame-ancestors 'none'"
    )
    assert security.parse_directives("upgrade-insecure-requests") == {
        "upgrade-insecure-requests": ""
    }
    assert security.parse_directives("  \n ; ") == {}


@pytest.mark.parametrize(
    "text",
    [
        "frame-ancestors *",  # follows X-Frame-Options
        "scrip-src 'self'",  # unknown directive
        "img-src 'self\"",  # broken quote
        "img-src a,b",  # a comma would start another policy
    ],
)
def test_parse_directives_refuses(text: str) -> None:
    with pytest.raises(ValueError):
        security.parse_directives(text)


def _client_with_policy(monkeypatch, extra: str, report_only: bool) -> TestClient:
    async def site_policy():
        return security.parse_directives(extra), report_only

    monkeypatch.setattr(security, "site_policy", site_policy)
    return _client()


def test_site_directives_enforced(monkeypatch) -> None:
    headers = (
        _client_with_policy(monkeypatch, "img-src 'self' https://tiles.example", False)
        .get("/plain")
        .headers
    )
    assert "img-src 'self' https://tiles.example" in headers["content-security-policy"]
    assert "content-security-policy-report-only" not in headers


def test_report_only_keeps_the_default_enforced(monkeypatch) -> None:
    headers = _client_with_policy(monkeypatch, "script-src 'self'", True).get("/framed").headers
    assert "script-src" not in headers["content-security-policy"]
    report = headers["content-security-policy-report-only"]
    assert "script-src 'self'" in report and "frame-ancestors 'self'" in report


@pytest.mark.asyncio
async def test_site_policy_reads_settings_until_a_write(ctx, monkeypatch) -> None:
    from types import SimpleNamespace

    import conftest as _cf

    # Only a key here: the registry and sessions stay the test's own.
    monkeypatch.setattr(security, "current_site", SimpleNamespace(get=lambda: "test"))
    monkeypatch.setattr(security.site_manager, "get_session_maker", lambda _s: _cf.TestSessionLocal)
    monkeypatch.setattr(security.site_manager, "get_engine", lambda _s: _cf.test_engine)
    security._policies.clear()
    try:
        await ctx.db.set_value(
            "SystemSettings", "SystemSettings", {"csp_directives": "img-src 'self' data:"}
        )
        await ctx.db._session().commit()
        assert await _site_policy() == ({"img-src": "'self' data:"}, False)

        await ctx.db.set_value("SystemSettings", "SystemSettings", {"csp_report_only": 1})
        await ctx.db._session().commit()
        assert await _site_policy() == ({"img-src": "'self' data:"}, True)
    finally:
        security._policies.clear()


@pytest.mark.asyncio
async def test_settings_refuse_a_bad_policy(ctx) -> None:
    from grunt.errors import APIError

    with pytest.raises(APIError):
        await ctx.save_doc(
            "SystemSettings", "SystemSettings", {"csp_directives": "frame-ancestors *"}
        )
