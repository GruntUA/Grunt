"""CAPTCHA in front of sign-in, registration, password recovery and emailed codes."""

import pytest

from grunt.auth.users import create_user, get_user_by_email
from grunt.captcha.base import Mode
from grunt.captcha.registry import captcha_registry
from tests.captcha_fakes import captcha as captcha

_API = "/api/v1/method/grunt.auth.user_api."
_WIDGET = "/api/v1/method/grunt.captcha.api.get_widget"
_GOOD = {"X-Captcha-Token": "good"}
_NEW = {"email": "new@x.ua", "password": "S3cret-pass", "full_name": "New User"}


async def _login(client, password: str, email: str = "ivan@x.ua", headers=None):
    return await client.post(
        f"{_API}login_api", json={"email": email, "password": password}, headers=headers
    )


def _code(resp) -> str | None:
    return (resp.json().get("error") or {}).get("code")


@pytest.fixture
async def ivan(ctx, db_session):
    user = await create_user("ivan@x.ua", "S3cret-pass", "Ivan", "Ivanenko", None)
    await db_session.commit()
    return user


@pytest.fixture
def mail(monkeypatch):
    sent: list[str] = []

    async def queue_email(session, to, **_kwargs):
        sent.append(to)
        return "queued"

    async def account(session):
        return "account"

    from grunt.email.service import EmailService, email_service

    monkeypatch.setattr(email_service, "queue_email", queue_email)
    monkeypatch.setattr(EmailService, "resolve_outgoing_account_id", staticmethod(account))
    return sent


async def test_third_failure_asks_for_captcha(client, ivan, captcha):
    for _ in range(3):
        assert (await _login(client, "wrong")).status_code == 401
    refused = await _login(client, "S3cret-pass")
    assert (refused.status_code, _code(refused)) == (403, "CAPTCHA_REQUIRED")
    assert (await _login(client, "S3cret-pass", headers=_GOOD)).status_code == 200


async def test_sign_in_clears_the_address(client, ivan, captcha):
    from grunt.captcha import failures

    await _login(client, "wrong")
    assert await failures.reached("ivan@x.ua", None, 1)
    await _login(client, "S3cret-pass")
    assert not await failures.reached("ivan@x.ua", None, 1)


async def test_unknown_address_behaves_the_same(client, ivan, captcha):
    from grunt.captcha import failures

    async def answers(email: str) -> list:
        failures._counter._counters.clear()
        got = [await _login(client, "wrong", email) for _ in range(4)]
        return [(r.status_code, _code(r)) for r in got]

    assert await answers("ivan@x.ua") == await answers("nobody@x.ua")


async def test_password_is_not_checked_without_captcha(client, ivan, captcha, monkeypatch):
    captcha.modes = {"login": Mode.ALWAYS}

    async def authenticate(*_args):
        raise AssertionError("the password was looked at")

    monkeypatch.setattr("grunt.auth.user_api.authenticate", authenticate)
    assert _code(await _login(client, "S3cret-pass")) == "CAPTCHA_REQUIRED"


@pytest.mark.parametrize("method", ["register", "register_full_name_api"])
async def test_registration_needs_captcha(client, ctx, captcha, method):
    body = dict(_NEW)
    if method == "register":
        body["first_name"], body["last_name"] = body.pop("full_name").split()
    assert _code(await client.post(f"{_API}{method}", json=body)) == "CAPTCHA_REQUIRED"
    assert await get_user_by_email("new@x.ua") is None
    assert (await client.post(f"{_API}{method}", json=body, headers=_GOOD)).status_code == 200


async def test_recovery_needs_captcha(client, ivan, captcha, mail):
    body = {"email": "ivan@x.ua"}
    refused = await client.post(f"{_API}forgot_password_api", json=body)
    assert _code(refused) == "CAPTCHA_REQUIRED"
    assert mail == []
    await client.post(f"{_API}forgot_password_api", json=body, headers=_GOOD)
    assert mail == ["ivan@x.ua"]


async def test_email_code_needs_captcha_before_the_address_limit(
    client, ivan, captcha, mail, monkeypatch
):
    """A bot must not use up someone's codes."""
    from grunt.auth.providers import email_link
    from grunt.config import settings

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(email_link, "_code_requests", type(email_link._code_requests)(900))
    ip = iter(range(1, 200))

    async def begin(headers=None):
        return await client.post(
            "/api/v1/auth/email/begin",
            json={"email": "ivan@x.ua"},
            headers={"X-Forwarded-For": f"198.51.100.{next(ip)}", **(headers or {})},
        )

    monkeypatch.setattr("grunt.middleware.rate_limit._AUTH_STRICT_PATHS", {})
    for _ in range(email_link._CODES_PER_ADDRESS + 1):
        assert _code(await begin()) == "CAPTCHA_REQUIRED"
    assert mail == []
    assert (await begin(_GOOD)).status_code == 200
    assert mail == ["ivan@x.ua"]


async def test_second_factor_and_code_entry_are_not_covered(client, ctx, captcha):
    mfa = await client.post(f"{_API}mfa_login_api", json={"mfa_token": "x", "code": "1"})
    assert _code(mfa) == "UNAUTHORIZED"
    code = await client.post(
        "/api/v1/auth/email/complete", json={"challenge_token": "x", "code": "1"}
    )
    assert _code(code) == "UNAUTHORIZED"


async def test_nothing_changes_without_the_app(client, ivan, monkeypatch):
    monkeypatch.setattr(captcha_registry, "policy", lambda: None)
    assert (await client.post(f"{_API}register_full_name_api", json=_NEW)).status_code == 200
    for _ in range(4):
        assert (await _login(client, "wrong")).status_code == 401
    assert (await _login(client, "S3cret-pass")).status_code == 200


async def test_get_widget(client, ctx, captcha):
    shown = await client.get(_WIDGET, params={"place": "registration"})
    assert shown.json()["data"]["module"] == "/assets/fake/fake.js"
    captcha.modes = {"registration": Mode.NEVER}
    assert (await client.get(_WIDGET, params={"place": "registration"})).json()["data"] is None
    assert (await client.get(_WIDGET, params={"place": "nowhere"})).status_code == 404
