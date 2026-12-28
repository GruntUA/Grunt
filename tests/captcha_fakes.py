"""A CAPTCHA app for tests: a provider that takes one token and a settable policy."""

from collections.abc import Iterator
from typing import Any

import pytest

from grunt.captcha import failures
from grunt.captcha.base import CaptchaPolicy, CaptchaProvider, Mode, Place, Rule, Verdict
from grunt.captcha.registry import captcha_registry


class FakeProvider(CaptchaProvider):
    name = "fake"
    label = "Fake"
    module = "/assets/fake/fake.js"

    def __init__(self) -> None:
        super().__init__()
        self.verdict: Verdict | Exception | None = None  # None: judge the token
        self.seen: list[tuple[str, str | None, str]] = []

    async def options(self, place: str) -> dict[str, Any]:
        return {"key": "public"}

    async def verify(self, token: str, ip: str | None, place: str) -> Verdict:
        self.seen.append((token, ip, place))
        if isinstance(self.verdict, Exception):
            raise self.verdict
        if self.verdict is not None:
            return self.verdict
        return Verdict.PASSED if token == "good" else Verdict.REFUSED


class FakePolicy(CaptchaPolicy):
    """Every place in its default mode until ``modes`` says otherwise."""

    def __init__(self) -> None:
        self.provider = FakeProvider()
        self.modes: dict[str, Mode] = {}
        self.error: Exception | None = None
        self.disabled = False

    async def rule(self, place: Place) -> Rule | None:
        if self.error:
            raise self.error
        if self.disabled:
            return None
        return Rule(self.modes.get(place.name, place.default), self.provider)

    async def disable(self) -> None:
        self.disabled = True


@pytest.fixture
def captcha(monkeypatch) -> Iterator[FakePolicy]:
    """The site has a CAPTCHA app; the failure counter starts empty."""
    policy = FakePolicy()
    monkeypatch.setattr(captcha_registry, "policy", lambda: policy)
    failures._counter._counters.clear()
    yield policy
    failures._counter._counters.clear()
