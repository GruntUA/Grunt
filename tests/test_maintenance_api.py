"""Maintenance status for Desk, the admin switch, and the realtime notice."""

import asyncio

import pytest

from grunt.site import maintenance, maintenance_api
from grunt.site.manager import current_site, site_manager

M = "/api/v1/method/grunt.site.maintenance_api"


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    name = current_site.get()
    (tmp_path / name).mkdir()
    (tmp_path / name / "grunt.site").write_text("{}")
    maintenance.reset_cache()
    yield name
    maintenance.reset_cache()


async def _user(client) -> dict[str, str]:
    """A second account - no System Manager role."""
    r = await client.post(
        "/api/v1/method/grunt.auth.user_api.register_full_name_api",
        json={"email": "user@grunt.example.com", "password": "secret", "full_name": "Plain User"},
    )
    assert r.status_code == 200, r.text
    r = await client.post(
        "/api/v1/method/grunt.auth.user_api.login_api",
        json={"email": "user@grunt.example.com", "password": "secret"},
    )
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


async def test_get_status_inactive(client, auth_headers, site):
    r = await client.get(f"{M}.get_status", headers=auth_headers)

    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["active"] is False
    assert data["message"] == ""
    assert data["enabled_at"] is None
    assert data["source"] is None
    assert data["announcements"] == []


async def test_get_status_active_has_message(client, auth_headers, site):
    maintenance.enable(site, "Оновлення системи", source="update")

    data = (await client.get(f"{M}.get_status", headers=auth_headers)).json()["data"]

    assert data["active"] is True
    assert data["message"] == "Оновлення системи"
    assert data["source"] == "update"
    assert data["enabled_at"]


async def test_get_status_lists_announcements_for_any_user(client, auth_headers, site, ctx):
    await ctx.new_doc("SystemAnnouncement", {"message": "Планові роботи о 18:00"})
    await ctx.db._session().commit()
    user = await _user(client)

    data = (await client.get(f"{M}.get_status", headers=user)).json()["data"]

    assert [a["message"] for a in data["announcements"]] == ["Планові роботи о 18:00"]


async def test_set_mode_requires_system_manager(client, auth_headers, site):
    user = await _user(client)

    r = await client.post(f"{M}.set_mode", json={"active": True}, headers=user)

    assert r.status_code == 403, r.text
    assert not maintenance.is_active(site)


async def test_set_mode_toggles_file(client, auth_headers, site):
    r = await client.post(
        f"{M}.set_mode", json={"active": True, "message": "Роботи"}, headers=auth_headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["active"] is True
    state = maintenance.get(site)
    assert state is not None and state.message == "Роботи" and state.source == "manual"

    r = await client.post(f"{M}.set_mode", json={"active": False}, headers=auth_headers)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["active"] is False
    assert not maintenance.path(site).exists()


async def test_watch_broadcasts_on_change(site, monkeypatch):
    sent = []

    async def broadcast(**kwargs):
        sent.append(kwargs["event"])

    monkeypatch.setattr(maintenance_api, "broadcast", broadcast)
    monkeypatch.setattr(maintenance, "STAT_INTERVAL", 0.0)

    watcher = asyncio.create_task(maintenance_api.watch_maintenance(interval=0.01))
    try:
        await asyncio.sleep(0.05)
        assert sent == []  # nothing changed yet

        maintenance.enable(site, "x")
        await asyncio.sleep(0.05)
        assert sent == ["maintenance"]

        maintenance.disable(site)
        await asyncio.sleep(0.05)
        assert sent == ["maintenance", "maintenance"]
    finally:
        watcher.cancel()
