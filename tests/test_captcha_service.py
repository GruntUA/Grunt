"""``require_captcha``: when a place asks, and what each answer does."""

import pytest
from starlette.requests import Request

from grunt.captcha import failures, registry
from grunt.captcha.base import Mode, Place, Verdict
from grunt.captcha.registry import captcha_registry
from grunt.captcha.service import captcha_widget, require_captcha
from grunt.errors import APIError, not_found
from tests.captcha_fakes import captcha as captcha


def _request(token: str | None = None, ip: str = "203.0.113.5") -> Request:
    headers = [(b"x-captcha-token", token.encode())] if token else []
    return Request({"type": "http", "headers": headers, "client": (ip, 1)})


async def _asks(place: str, **kwargs) -> bool:
    try:
        await require_captcha(place, _request(), **kwargs)
    except APIError as exc:
        assert exc.code == "CAPTCHA_REQUIRED"
        return True
    return False


async def test_no_policy_passes(monkeypatch):
    monkeypatch.setattr(captcha_registry, "policy", lambda: None)
    assert not await _asks("registration")
    assert await captcha_widget("registration") is None


async def test_call_from_code_passes(captcha):
    await require_captcha("registration", None)


async def test_modes(captcha):
    captcha.modes = {"registration": Mode.NEVER}
    assert not await _asks("registration")
    assert await _asks("password_recovery")


async def test_as_asked_follows_the_form(captcha, monkeypatch):
    form = Place("form", "Forms", (Mode.AS_ASKED,), Mode.AS_ASKED)
    monkeypatch.setitem(captcha_registry._places, "form", (form, "grunt"))
    assert await _asks("form", wanted=True)
    assert not await _asks("form", wanted=False)
    assert await captcha_widget("form", wanted=False) is None


async def test_token_from_header_and_argument(captcha):
    await require_captcha("registration", _request("good"))
    await require_captcha("registration", _request(), token="good")
    assert captcha.provider.seen == [("good", "203.0.113.5", "registration")] * 2


@pytest.mark.parametrize(
    ("token", "verdict", "status", "code"),
    [
        (None, None, 403, "CAPTCHA_REQUIRED"),
        ("bad", None, 403, "CAPTCHA_FAILED"),
        ("good", Verdict.UNAVAILABLE, 503, "CAPTCHA_UNAVAILABLE"),
        ("good", RuntimeError("boom"), 503, "CAPTCHA_UNAVAILABLE"),
    ],
)
async def test_verdicts(captcha, token, verdict, status, code):
    captcha.provider.verdict = verdict
    with pytest.raises(APIError) as err:
        await require_captcha("registration", _request(token))
    assert (err.value.status_code, err.value.code) == (status, code)
    assert err.value.details == [{"place": "registration"}]


async def test_unavailable_lets_sign_in_through(captcha):
    """Or the administrator who could switch it off is locked out."""
    captcha.modes = {"login": Mode.ALWAYS}
    captcha.provider.verdict = Verdict.UNAVAILABLE
    await require_captcha("login", _request("good"))


@pytest.mark.parametrize("error", [RuntimeError("settings unreadable"), not_found(), KeyError("x")])
async def test_policy_error_is_an_outage(captcha, error):
    """Also an APIError: that is what reading a missing settings DocType raises."""
    captcha.error = error
    await require_captcha("login", _request())
    with pytest.raises(APIError) as err:
        await require_captcha("registration", _request())
    assert err.value.code == "CAPTCHA_UNAVAILABLE"
    # Not "off": the page has to say why the form will be refused.
    broken = await captcha_widget("registration")
    assert broken and (broken["module"], broken["required"]) == (None, True)
    login = await captcha_widget("login")
    assert login and login["required"] is False


async def test_provider_api_error_is_an_outage(captcha):
    captcha.modes = {"login": Mode.ALWAYS}
    captcha.provider.verdict = not_found()
    await require_captcha("login", _request("good"))


async def test_widget_without_options_is_broken_not_off(captcha, monkeypatch):
    async def options(place):
        raise KeyError("settings")

    monkeypatch.setattr(captcha.provider, "options", options)
    widget = await captcha_widget("registration")
    assert widget and (widget["module"], widget["required"]) == (None, True)


async def test_failures_by_address(captcha):
    for n in range(3):
        assert not await _asks("login", identity="ivan@x.ua")
        await failures.count("ivan@x.ua", f"198.51.100.{n}")
    assert await _asks("login", identity="ivan@x.ua")
    assert not await _asks("login", identity="olha@x.ua")


async def test_failures_by_ip(captcha):
    for n in range(3):
        await failures.count(f"user{n}@x.ua", "203.0.113.5")
    assert await _asks("login", identity="olha@x.ua")


async def test_identity_is_normalized(captcha):
    for typed in (" Ivan@X.ua ", "ivan@x.ua", "IVAN@X.UA"):
        await failures.count(typed, None)
    assert await failures.reached("ivan@x.ua", None, 3)


async def test_failures_expire(captcha):
    assert failures._counter._window == 15 * 60
    await failures.count("ivan@x.ua", None)
    assert await failures.reached("ivan@x.ua", None, 1)
    for window in failures._counter._counters.values():
        window.reset_at = 0
    assert not await failures.reached("ivan@x.ua", None, 1)


async def test_forget_keeps_the_ip_count(captcha):
    """Signing in to one's own account must not clear the way for guessing others."""
    await failures.count("ivan@x.ua", "203.0.113.5")
    await failures.forget("ivan@x.ua")
    assert not await failures.reached("ivan@x.ua", None, 1)
    assert await failures.reached(None, "203.0.113.5", 1)


async def test_failures_are_per_site(captcha, monkeypatch):
    monkeypatch.setattr(registry, "site_name", lambda: "one")
    await failures.count("ivan@x.ua", None)
    monkeypatch.setattr(registry, "site_name", lambda: "two")
    assert not await failures.reached("ivan@x.ua", None, 1)


async def test_widget(captcha):
    assert await captcha_widget("registration") == {
        "place": "registration",
        "provider": "fake",
        "module": "/assets/fake/fake.js",
        "options": {"key": "public"},
        "required": True,
    }
    login = await captcha_widget("login")
    assert login and login["required"] is False
    captcha.modes = {"registration": Mode.NEVER}
    assert await captcha_widget("registration") is None
