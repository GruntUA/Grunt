"""CAPTCHA for whoever runs the server: the health report and ``grunt captcha disable``."""

from click.testing import CliRunner

from grunt.captcha.registry import captcha_registry
from grunt.cli import captcha as command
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


async def _run_here(site, action):
    return await action()
