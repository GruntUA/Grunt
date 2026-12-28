"""The access log answers "who did what": every request leaves a line - a
500 and a 429 too - with the client's address and the signed-in user."""

import pytest
from httpx2 import ASGITransport, AsyncClient
from structlog.testing import capture_logs

from grunt.api.context import whitelist
from grunt.auth.users import create_user
from grunt.main import app
from grunt.middleware import rate_limit

HERE = "/api/v1/method/tests.security.test_access_log"
M = "/api/v1/method/grunt.auth.user_api"
EMAIL = "logged@grunt.example.com"
IP = "198.51.100.7"


@whitelist(method="GET", allow_guest=True)
async def broken() -> None:
    raise RuntimeError("boom")


@pytest.fixture
async def http(client):
    """Answers a 500 as a server does, instead of raising it into the test."""
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(
        transport=transport, base_url="http://test", headers={"X-Real-IP": IP}
    ) as c:
        yield c


def _lines(logs: list, event: str = "http.request") -> list:
    return [line for line in logs if line["event"] == event]


async def test_a_500_is_logged_with_the_address(http):
    with capture_logs() as logs:
        assert (await http.get(f"{HERE}.broken")).status_code == 500
    (line,) = _lines(logs)
    assert (line["status_code"], line["ip"], line["user"]) == (500, IP, None)


async def test_a_429_is_logged(http, monkeypatch):
    monkeypatch.setattr(rate_limit.shared, "get", lambda: None)
    monkeypatch.setattr(rate_limit.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(rate_limit.settings, "rate_limit_anon", 1)
    with capture_logs() as logs:
        for _ in range(3):
            await http.get("/api/v1/method/grunt.nosuch.x", headers={"X-Real-IP": "198.51.100.8"})
    assert [line["status_code"] for line in _lines(logs)] == [404, 429, 429]


async def test_sign_ins_and_the_user_are_logged(ctx, http):
    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        user = await create_user(EMAIL, "Correct-horse-1", "Log", "Ged", None)
    await ctx.db._session().commit()

    with capture_logs() as logs:
        await http.post(f"{M}.login_api", json={"email": EMAIL, "password": "wrong"})
        # No such account: it may be a password typed into the wrong field.
        for typed in ("no@grunt.example.com", "P@ssw0rd.123"):
            await http.post(f"{M}.login_api", json={"email": typed, "password": "x"})
    failed = _lines(logs, "auth.login_failed")
    assert [(f["ip"], f["email"], f["reason"]) for f in failed] == [
        (IP, EMAIL, "credentials"),
        (IP, None, "credentials"),
        (IP, None, "credentials"),
    ]
    for typed in ("wrong", "no@grunt.example.com", "P@ssw0rd.123"):
        assert typed not in str(logs)

    with capture_logs() as logs:
        r = await http.post(f"{M}.login_api", json={"email": EMAIL, "password": "Correct-horse-1"})
    (line,) = _lines(logs, "auth.login")
    assert (line["ip"], line["user"], line["method"]) == (IP, user.name, "password")

    token = r.json()["data"]["access_token"]
    with capture_logs() as logs:
        await http.get(f"{M}.whoami", headers={"Authorization": f"Bearer {token}"})
        await http.get("/api/v1/auth/methods", headers={"Authorization": f"Bearer {token}"})
    assert [line["user"] for line in _lines(logs)] == [user.name, user.name]


async def test_a_refused_request_still_names_its_user(ctx, http, monkeypatch):
    from grunt.auth.doctypes.ApiKey.api_key import create_api_key
    from grunt.auth.service import create_access_token

    async with ctx.system_context(ctx.db._session(), ctx.get_engine()):
        await create_user("first@grunt.example.com", "Correct-horse-1", "F", "A", None)
        user = await create_user(EMAIL, "Correct-horse-1", "Log", "Ged", None)
        key = (await create_api_key("reader", read_only=True, user=user))["key"]
    await ctx.db._session().commit()

    with capture_logs() as logs:
        r = await http.post(f"{M}.update_me_api", json={}, headers={"X-Api-Key": key})
    assert r.status_code == 403
    assert [line["user"] for line in _lines(logs)] == [user.name]

    bearer = {"Authorization": f"Bearer {create_access_token(user)}"}
    monkeypatch.setattr(rate_limit.shared, "get", lambda: None)
    monkeypatch.setattr(rate_limit.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(rate_limit.settings, "rate_limit_user", 0)
    with capture_logs() as logs:
        assert (await http.get(f"{M}.whoami", headers=bearer)).status_code == 429
    assert [line["user"] for line in _lines(logs)] == [user.name]
