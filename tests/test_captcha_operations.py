"""CAPTCHA for whoever runs the server: the health report and ``grunt captcha disable``."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

from click.testing import CliRunner

from grunt.captcha.registry import captcha_registry
from grunt.cli import captcha as command
from grunt.db.commit import on_commit
from grunt.monitoring import health
from tests.captcha_fakes import captcha as captcha


async def test_health_reports_an_app_that_will_not_load(ctx, monkeypatch):
    def policy():
        raise RuntimeError("no altcha")

    monkeypatch.setattr(captcha_registry, "policy", policy)
    (found,) = health._captcha_rows("c")
    assert found["status"] == health.ERROR


async def test_health_is_silent_otherwise(ctx, monkeypatch, captcha):
    assert health._captcha_rows("c") == []
    monkeypatch.setattr(captcha_registry, "policy", lambda: None)
    assert health._captcha_rows("c") == []


def test_disable_command(monkeypatch, captcha):
    monkeypatch.setattr(command, "_with_site", _run_here)
    result = CliRunner().invoke(command.captcha_group, ["disable", "--site", "x"])
    assert result.exit_code == 0, result.output
    assert captcha.disabled


def test_disable_command_without_the_app(monkeypatch):
    monkeypatch.setattr(command, "_with_site", _run_here)
    monkeypatch.setattr(captcha_registry, "policy", lambda: None)
    result = CliRunner().invoke(command.captcha_group, ["disable", "--site", "x"])
    assert result.exit_code == 0
    assert "not installed" in result.output


async def test_the_command_waits_for_the_other_processes_to_hear(monkeypatch):
    """The cache message goes out after the commit: leaving earlier would drop it."""
    heard = []

    async def send() -> None:
        await asyncio.sleep(0.01)
        heard.append("policy")

    @asynccontextmanager
    async def session_of(site):
        yield AsyncMock(), None

    async def nothing(*args, **kwargs):
        return None

    async def action() -> bool:
        on_commit(send)
        return True

    monkeypatch.setattr(command, "resolve_site", lambda site: "x")
    monkeypatch.setattr(command, "_site_session", session_of)
    monkeypatch.setattr(command, "load_external_apps", nothing)
    monkeypatch.setattr(command.site_manager, "get_installed_apps", lambda site: [])
    assert await command._with_site("x", action)
    assert heard == ["policy"]


async def _run_here(site, action):
    return await action()
