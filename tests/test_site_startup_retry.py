"""A site that meets a locked database at boot (SQLite: another process
starting at the same time) is retried; still locked, the boot fails - so the
supervisor restarts the process instead of it running on with no DocTypes.
Any other error stays the site's own: logged, and the other sites come up."""

import sqlite3

import pytest

from grunt.db.dialects import dialect_for
from grunt.startup import lifespan


@pytest.fixture
def one_site(monkeypatch):
    monkeypatch.setattr(lifespan.site_manager, "get_sites", lambda: ["retry.test"])
    monkeypatch.setattr(lifespan, "SITE_STARTUP_RETRY_DELAY", 0)
    monkeypatch.setattr(lifespan, "_is_locked", lambda site, exc: "locked" in str(exc))


async def test_a_locked_start_is_retried(one_site, monkeypatch):
    calls = []

    async def flaky(site):
        calls.append(site)
        if len(calls) < 3:
            raise RuntimeError("database is locked")

    monkeypatch.setattr(lifespan, "_bring_up_site", flaky)
    await lifespan._bring_up_sites()
    assert calls == ["retry.test"] * 3


async def test_a_site_that_never_comes_up_fails_the_boot(one_site, monkeypatch):
    calls = []

    async def broken(site):
        calls.append(site)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(lifespan, "_bring_up_site", broken)
    with pytest.raises(RuntimeError, match="retry.test"):
        await lifespan._bring_up_sites()
    assert len(calls) == lifespan.SITE_STARTUP_ATTEMPTS


async def test_a_broken_site_does_not_take_the_others_down(one_site, monkeypatch):
    monkeypatch.setattr(lifespan.site_manager, "get_sites", lambda: ["bad.test", "ok.test"])
    calls = []

    async def bring_up(site):
        calls.append(site)
        if site == "bad.test":
            raise RuntimeError("file is not a database")

    monkeypatch.setattr(lifespan, "_bring_up_site", bring_up)
    await lifespan._bring_up_sites()
    assert calls == ["bad.test", "ok.test"]  # no retries for a non-lock error


async def test_prefetch_names_raises_a_locked_database(monkeypatch):
    """Swallowed as "table missing", a lock left the registry empty."""
    from grunt.metadata import registry as registry_module

    async def locked(session):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(registry_module.store, "names", locked)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await registry_module.DocTypeRegistry().prefetch_names("sqlite")  # type: ignore[arg-type]


async def test_sqlite_lock_is_told_by_its_result_code(tmp_path):
    """``Dialect.is_locked`` reads SQLITE_BUSY off a real driver error."""
    path = tmp_path / "lock.db"
    holder = sqlite3.connect(path, isolation_level=None)
    other = sqlite3.connect(path, timeout=0, isolation_level=None)
    try:
        holder.execute("CREATE TABLE t (x)")
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError) as caught:
            other.execute("SELECT * FROM t")
        sqlite = dialect_for("sqlite")
        assert sqlite.is_locked(caught.value)
        assert not sqlite.is_locked(sqlite3.OperationalError("no such table: t"))
    finally:
        holder.close()
        other.close()
