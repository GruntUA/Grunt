"""A site that fails to come up at boot (SQLite locked by another process
starting at the same time) is retried; still failing, the boot fails - so the
supervisor restarts the process instead of it running on with no DocTypes."""

import pytest

from grunt.startup import lifespan


@pytest.fixture
def one_site(monkeypatch):
    monkeypatch.setattr(lifespan.site_manager, "get_sites", lambda: ["retry.test"])
    monkeypatch.setattr(lifespan, "SITE_STARTUP_RETRY_DELAY", 0)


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


async def test_prefetch_names_raises_a_locked_database(monkeypatch):
    """Swallowed as "table missing", a lock left the registry empty."""
    from grunt.metadata import registry as registry_module

    async def locked(session):
        raise RuntimeError("(sqlite3.OperationalError) database is locked")

    monkeypatch.setattr(registry_module.store, "names", locked)
    with pytest.raises(RuntimeError, match="locked"):
        await registry_module.DocTypeRegistry().prefetch_names(None)
