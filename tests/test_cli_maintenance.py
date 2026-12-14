"""``grunt maintenance on|off|status``."""

import pytest
from click.testing import CliRunner

from grunt.cli import maintenance as cli
from grunt.site import maintenance
from grunt.site.manager import current_site, site_manager

SITE = "cli.test"


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    (tmp_path / SITE).mkdir()
    (tmp_path / SITE / "grunt.site").write_text("{}")
    (tmp_path / "currentsite.txt").write_text(SITE)
    maintenance.reset_cache()
    token = current_site.set("")  # a CLI process: the site comes from currentsite.txt
    yield
    current_site.reset(token)
    maintenance.reset_cache()


def _run(*args: str):
    result = CliRunner().invoke(cli.maintenance_group, list(args))
    assert result.exit_code == 0, result.output
    return result


def test_on_creates_flag():
    _run("on", "Оновлення о 18:00")

    state = maintenance.get(SITE)
    assert state is not None
    assert state.message == "Оновлення о 18:00"
    assert state.source == "manual"
    assert state.by == "cli"


def test_on_without_message_and_site_option():
    """No message: Desk shows its own (translated) text."""
    _run("on", "--site", SITE, "--source", "update")

    state = maintenance.get(SITE)
    assert state is not None and state.message == "" and state.source == "update"


def test_off_source_update_keeps_manual():
    maintenance.enable(SITE, "ручний", source="manual")

    result = _run("off", "--source", "update")

    assert maintenance.is_active(SITE)
    assert "manual" in result.output


def test_off_source_update_removes_update():
    maintenance.enable(SITE, "x", source="update")

    _run("off", "--source", "update")

    assert not maintenance.is_active(SITE)


def test_off_removes_any():
    maintenance.enable(SITE, "x", source="manual")

    _run("off")

    assert not maintenance.is_active(SITE)


def test_off_when_inactive_is_ok():
    result = _run("off")

    assert result.output.strip()


def test_status_prints_message():
    assert "off" in _run("status").output.lower()

    maintenance.enable(SITE, "Тривають роботи", source="update")
    output = _run("status").output

    assert "Тривають роботи" in output
    assert "update" in output


def test_on_source_update_keeps_manual():
    """`grunt update` must not take over (and later turn off) a mode set by hand."""
    maintenance.enable(SITE, "ручний", source="manual")

    _run("on", "Оновлення системи", "--source", "update")

    state = maintenance.get(SITE)
    assert state is not None and state.source == "manual" and state.message == "ручний"
