"""The maintenance-mode flag file (``sites/<site>/maintenance.json``)."""

import json

import pytest

from grunt.site import maintenance
from grunt.site.manager import current_site, site_manager

SITE = "flag.test"


@pytest.fixture
def sites(tmp_path, monkeypatch):
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    (tmp_path / SITE).mkdir()
    maintenance.reset_cache()
    yield tmp_path
    maintenance.reset_cache()


def test_enable_writes_file_and_get_returns_state(sites):
    state = maintenance.enable(SITE, "Оновлення", source="update", by="cli")

    data = json.loads((sites / SITE / "maintenance.json").read_text())
    assert data["message"] == "Оновлення"
    assert data["source"] == "update"
    assert data["by"] == "cli"
    assert data["enabled_at"]
    assert maintenance.get(SITE) == state
    assert maintenance.is_active(SITE)
    assert not list((sites / SITE).glob("*.tmp"))


def test_disable_removes_file_returns_true_then_false(sites):
    maintenance.enable(SITE, "x")
    assert maintenance.disable(SITE) is True
    assert not (sites / SITE / "maintenance.json").exists()
    assert maintenance.get(SITE) is None
    assert maintenance.disable(SITE) is False


def test_get_none_when_no_file(sites):
    assert maintenance.get(SITE) is None
    assert not maintenance.is_active(SITE)


def test_change_by_other_process_seen_after_cache_window(sites, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(maintenance, "_monotonic", lambda: clock[0])
    assert maintenance.get(SITE) is None

    # Another process (the CLI) writes the file.
    (sites / SITE / "maintenance.json").write_text(
        json.dumps({"enabled_at": "t", "message": "m", "source": "manual", "by": "cli"})
    )
    assert maintenance.get(SITE) is None  # still within the stat window

    clock[0] += 1.1
    state = maintenance.get(SITE)
    assert state is not None and state.message == "m"


def test_corrupt_json_counts_as_active(sites):
    (sites / SITE / "maintenance.json").write_text("{not json")
    state = maintenance.get(SITE)
    assert state is not None
    assert state.message == ""
    assert maintenance.is_active(SITE)


def test_is_active_uses_current_site(sites):
    maintenance.enable(SITE, "x")
    token = current_site.set(SITE)
    try:
        assert maintenance.is_active()
    finally:
        current_site.reset(token)


def test_is_active_without_site_is_false(sites):
    token = current_site.set("")
    try:
        assert maintenance.is_active() is False
    finally:
        current_site.reset(token)


def test_allow_writes_context_resets():
    assert maintenance.writes_allowed() is False
    with maintenance.allow_writes():
        assert maintenance.writes_allowed() is True
    assert maintenance.writes_allowed() is False


def test_maintenance_error_status_503():
    err = maintenance.MaintenanceModeError("x")
    assert err.code == "MAINTENANCE"
    assert err.status_code == 503


def test_unreadable_flag_dir_counts_as_active(sites, monkeypatch):
    """A stat that fails for another reason than "no file" is not "writable"."""
    from pathlib import Path

    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if self.name == "maintenance.json":
            raise PermissionError("denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert maintenance.is_active(SITE)


def test_update_enable_keeps_manual(sites):
    maintenance.enable(SITE, "ручний", source="manual")

    state = maintenance.enable(SITE, "Оновлення", source="update")

    assert state.source == "manual" and state.message == "ручний"
    assert maintenance.get(SITE) == state


def test_disable_by_source_rereads_the_file(sites):
    maintenance.enable(SITE, "x", source="update")
    assert maintenance.get(SITE) is not None  # cached as "update"
    maintenance.enable(SITE, "ручний", source="manual")  # replaced meanwhile

    assert maintenance.disable(SITE, source="update") is False
    assert maintenance.is_active(SITE)
    assert maintenance.disable(SITE, source="manual") is True
