"""Maintenance mode: the database guard refuses writes, HTTP answers 503."""

import pytest
from sqlalchemy import text

from grunt.api.context import whitelist
from grunt.db import maintenance_guard
from grunt.site import maintenance
from grunt.site.manager import current_site, site_manager

_HERE = "/api/v1/method/tests.test_maintenance_guard"


@whitelist(method="POST")
async def read_only_post() -> int:
    """A POST that only reads (a report with a big filter body, say)."""
    import grunt

    return len(await grunt.db.get_all("Role", fields=["name"]))


@pytest.fixture
def maint(tmp_path, monkeypatch, engine):
    """The test site's flag in a temporary ``sites/``; the guard on the test engine
    and switched on as in a web/worker process."""
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    site = current_site.get()
    (tmp_path / site).mkdir()
    maintenance.reset_cache()
    maintenance_guard.install_write_guard(engine)
    monkeypatch.setattr(maintenance_guard, "_process_enabled", True)
    yield site
    maintenance.disable(site)
    maintenance.reset_cache()
    maintenance_guard.uninstall_write_guard(engine)


async def test_insert_blocked_when_active(client, auth_headers, maint):
    maintenance.enable(maint, "Оновлення системи")

    r = await client.post("/api/v1/docs/Role", json={"role_name": "Blocked"}, headers=auth_headers)

    assert r.status_code == 503, r.text
    body = r.json()
    assert body["error"]["code"] == "MAINTENANCE"
    assert body["error"]["message"]
    assert r.headers["Retry-After"] == "60"


async def test_read_only_post_method_works_when_active(client, auth_headers, maint):
    maintenance.enable(maint, "x")

    r = await client.post(f"{_HERE}.read_only_post", json={}, headers=auth_headers)

    assert r.status_code == 200, r.text


async def test_get_works_when_active(client, auth_headers, maint):
    maintenance.enable(maint, "x")

    r = await client.get("/api/v1/docs/Role", headers=auth_headers)

    assert r.status_code == 200, r.text


async def test_login_allowed_when_active(client, auth_headers, maint):
    maintenance.enable(maint, "x")

    r = await client.post(
        "/api/v1/method/grunt.auth.user_api.login_api",
        json={"email": "admin@grunt.example.com", "password": "secret"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["data"]["access_token"]


async def test_logout_allowed_when_active(client, auth_headers, maint):
    maintenance.enable(maint, "x")

    r = await client.post("/api/v1/method/grunt.auth.user_api.logout_api", headers=auth_headers)

    assert r.status_code == 200, r.text


async def test_guard_inactive_without_process_flag(client, auth_headers, maint, monkeypatch):
    monkeypatch.setattr(maintenance_guard, "_process_enabled", False)  # a CLI process
    maintenance.enable(maint, "x")

    r = await client.post("/api/v1/docs/Role", json={"role_name": "Cli"}, headers=auth_headers)

    assert r.status_code in (200, 201), r.text


async def test_writes_resume_after_disable(client, auth_headers, maint):
    maintenance.enable(maint, "x")
    r = await client.post("/api/v1/docs/Role", json={"role_name": "Later"}, headers=auth_headers)
    assert r.status_code == 503

    maintenance.disable(maint)
    r = await client.post("/api/v1/docs/Role", json={"role_name": "Later"}, headers=auth_headers)
    assert r.status_code in (200, 201), r.text


async def test_select_with_insert_word_in_string_not_blocked(engine, maint):
    maintenance.enable(maint, "x")
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT 'INSERT'"))).scalar() == "INSERT"
        assert (await conn.execute(text("/* c */  select 1"))).scalar() == 1


async def test_raw_write_raises_maintenance_error(engine, maint):
    maintenance.enable(maint, "x")
    async with engine.connect() as conn:
        with pytest.raises(maintenance.MaintenanceModeError):
            await conn.execute(text("  /* x */ update mm_nothing set x = 1"))


async def test_allow_writes_lets_raw_write_through(engine, maint):
    maintenance.enable(maint, "x")
    async with engine.connect() as conn:
        with maintenance.allow_writes():
            await conn.execute(text("CREATE TABLE mm_probe (x INTEGER)"))
            await conn.execute(text("DROP TABLE mm_probe"))


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("INSERT INTO t VALUES (1)", True),
        ("  -- note\n  update t set x = 1", True),
        ("/* a */ /* b */\n\tDELETE FROM t", True),
        ("/* multi\nline */ create table t (x int)", True),
        ("SELECT 'INSERT'", False),
        ("-- INSERT\nSELECT 1", False),
        ("/* DELETE */ select 1", False),
        ("WITH x AS (SELECT 1) SELECT * FROM x", False),
        ("/* unterminated", False),
        ("-- only a comment", False),
        ("", False),
    ],
)
def test_is_write(statement, expected):
    assert maintenance_guard.is_write(statement) is expected


def test_is_write_is_linear_on_comment_runs():
    """A crafted run of comments must not backtrack exponentially (CodeQL py/redos)."""
    import time

    start = time.perf_counter()
    assert maintenance_guard.is_write("/*" + "*//*" * 20_000) is False
    assert maintenance_guard.is_write("/**/" * 20_000 + "INSERT") is True
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("WITH x AS (SELECT 1) UPDATE t SET a = 1", True),
        ("with moved as (delete from t returning *) insert into u select * from moved", True),
        ("WITH x AS (SELECT 1) SELECT * FROM x", False),
    ],
)
def test_is_write_sees_writes_after_a_cte(statement, expected):
    assert maintenance_guard.is_write(statement) is expected


async def test_guard_checks_the_engines_own_site(engine, maint, monkeypatch, tmp_path):
    """A task bound to site B's engine (no current_site) is refused when B is read-only,
    whatever site the process falls back to."""
    (tmp_path / "b.site").mkdir()
    maintenance.enable("b.site", "x")
    monkeypatch.setattr(site_manager, "engines", {"b.site": engine})
    maintenance_guard.reset_engine_sites()
    token = current_site.set("")
    try:
        async with engine.connect() as conn:
            with pytest.raises(maintenance.MaintenanceModeError):
                await conn.execute(text("update mm_nothing set x = 1"))
    finally:
        current_site.reset(token)
        maintenance_guard.reset_engine_sites()
