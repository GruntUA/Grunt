"""CAPTCHA places, providers and the policy, declared in hooks.py."""

import sys
import types
from typing import Any

import pytest

from grunt.apps.consumers import HOOK_CONSUMERS, LoadContext
from grunt.captcha.base import CaptchaPolicy, CaptchaProvider, Mode, Place
from grunt.captcha.registry import CaptchaRegistry, captcha_registry


class _Maths(CaptchaProvider):
    name = "maths"
    label = "Maths"
    module = "/assets/fake/maths.js"


class _Policy(CaptchaPolicy):
    pass


@pytest.fixture
def registry(monkeypatch) -> CaptchaRegistry:
    """A registry of its own with one core place, on a site that has the "fake" app."""
    own = CaptchaRegistry()
    own.declare_place(Place("login", "Sign-in", (Mode.ALWAYS,), Mode.ALWAYS), "grunt")
    monkeypatch.setattr("grunt.apps.consumers.captcha_registry", own)
    monkeypatch.setattr(own, "_apps", lambda: {"grunt", "fake"})
    return own


@pytest.fixture
def fake_app(registry, monkeypatch, tmp_path):
    """Declares hook values of an app module that has a provider and a policy."""
    mod: Any = types.ModuleType("fake_captcha_app")
    mod.Maths = _Maths
    mod.Policy = _Policy
    monkeypatch.setitem(sys.modules, "fake_captcha_app", mod)
    ctx = LoadContext(app_name="fake", app_dir=tmp_path)

    def apply(key: str, value: Any) -> None:
        HOOK_CONSUMERS[key].apply(value, ctx)

    return apply


def test_core_places():
    places = {p.name: p for p in captcha_registry.places()}
    assert set(places) == {"login", "registration", "password_recovery", "email_code"}
    login = places.pop("login")
    assert login.modes == (Mode.NEVER, Mode.ALWAYS, Mode.AFTER_FAILURES)
    assert login.default is Mode.AFTER_FAILURES
    assert login.pass_when_unavailable
    for place in places.values():
        assert place.modes == (Mode.NEVER, Mode.ALWAYS)
        assert place.default is Mode.ALWAYS
        assert not place.pass_when_unavailable


def test_provider_is_imported_on_first_use(registry, fake_app):
    fake_app("captcha_providers", ["fake_captcha_app.Maths"])
    assert registry._classes == {}
    assert registry.providers() == {"maths": _Maths}


def test_broken_provider_path_is_logged_and_skipped(registry, fake_app):
    fake_app("captcha_providers", ["no_such_module.X", "fake_captcha_app.Maths"])
    assert set(registry.providers()) == {"maths"}


def test_an_app_does_not_take_over_a_place(registry, fake_app, monkeypatch):
    """Neither on its own site nor, sharing the process, on a site without it."""
    core = registry.place("login")
    fake_app("captcha_places", [Place("login", "Mine", (Mode.NEVER,), Mode.NEVER)])
    assert registry.place("login") is core
    assert [p.name for p in registry.places()] == ["login"]
    monkeypatch.setattr(registry, "_apps", lambda: {"grunt"})
    assert registry.place("login") is core


def test_two_apps_may_name_a_place_alike(registry, monkeypatch):
    """Each site sees the one of its own app."""
    places = {app: Place("appeal", app, (Mode.ALWAYS,), Mode.ALWAYS) for app in ("a", "b")}
    for app, place in places.items():
        registry.declare_place(place, app)
    for app, place in places.items():
        monkeypatch.setattr(registry, "_apps", lambda app=app: {"grunt", app})
        assert registry.place("appeal") is place


def test_app_not_on_this_site_is_left_out(registry, fake_app, monkeypatch):
    """Apps load per process; a site without the app must not feel it."""
    fake_app("captcha_places", [Place("appeal", "Appeals", (Mode.ALWAYS,), Mode.ALWAYS)])
    fake_app("captcha_providers", ["fake_captcha_app.Maths"])
    fake_app("captcha_policy", "fake_captcha_app.Policy")
    assert isinstance(registry.policy(), _Policy)
    assert "appeal" in {p.name for p in registry.places()}

    monkeypatch.setattr(registry, "_apps", lambda: {"grunt"})
    assert registry.policy() is None
    assert registry.providers() == {}
    assert "appeal" not in {p.name for p in registry.places()}
    assert registry.place("login").name == "login"


def test_policy_that_will_not_load_is_not_no_policy(registry, fake_app):
    """Or a missing dependency would silently open every form."""
    fake_app("captcha_policy", "no_such_module.Policy")
    for _ in range(2):  # the failure is remembered, the error is not swallowed
        with pytest.raises(RuntimeError):
            registry.policy()


def test_unknown_place_raises(registry):
    with pytest.raises(KeyError):
        registry.place("nowhere")


def test_apps_of_the_current_site(monkeypatch):
    from grunt.captcha import registry as module

    monkeypatch.setattr(module, "site_name", lambda: "one")
    installed = {"one": ["grunt", "captcha"]}
    monkeypatch.setattr(module.site_manager, "get_installed_apps", lambda site: installed[site])
    assert CaptchaRegistry()._apps() == {"grunt", "captcha"}
    monkeypatch.setattr(module, "site_name", lambda: None)
    assert CaptchaRegistry()._apps() == {"grunt"}


def test_provider_gets_its_settings():
    """The policy hands over what the provider named in ``needs``."""
    assert _Maths({"site_key": "pub"}).settings == {"site_key": "pub"}
    assert _Maths().settings == {}
    assert _Maths.origins == ()
