"""Per-site settings (``grunt.site.env``): each site signs with its own key,
whatever ``.env`` the process started with."""

import pytest

from grunt.config import settings
from grunt.site import env as site_env
from grunt.site.manager import current_site, site_manager

ENVS = {
    "a.example": {
        "SECRET_KEY": "key-of-site-a-long-enough-for-hmac-256",
        "DEBUG": "false",
        "REDIS_URL": "",
    },
    "b.example": {"SECRET_KEY": "key-of-site-b-long-enough-for-hmac-256"},
    "plain.example": {},
}


@pytest.fixture
def sites(monkeypatch):
    monkeypatch.setattr(site_manager, "read_site_env", lambda site: ENVS.get(site, {}))
    site_env.clear_cache()
    yield
    site_env.clear_cache()


def _as(site: str):
    class _Ctx:
        def __enter__(self):
            self.token = current_site.set(site)

        def __exit__(self, *exc):
            current_site.reset(self.token)

    return _Ctx()


def test_each_site_has_its_key_and_the_process_key_is_the_fallback(sites):
    with _as("a.example"):
        assert site_env.secret_key() == "key-of-site-a-long-enough-for-hmac-256"
    with _as("b.example"):
        assert site_env.secret_key() == "key-of-site-b-long-enough-for-hmac-256"
    with _as("plain.example"):
        assert site_env.secret_key() == settings.secret_key
    assert site_env.secret_key("b.example") == "key-of-site-b-long-enough-for-hmac-256"


def test_a_token_of_one_site_is_refused_by_another(sites):
    from grunt.auth.service import create_challenge_token, verify_challenge_token

    with _as("a.example"):
        token = create_challenge_token("mfa", uid="u1")
        assert verify_challenge_token(token, "mfa") is not None
    with _as("b.example"):
        assert verify_challenge_token(token, "mfa") is None


def test_signed_file_links_are_per_site(sites):
    from grunt.storage.signing import _signature

    with _as("a.example"):
        first = _signature("f1", 100)
    with _as("b.example"):
        assert _signature("f1", 100) != first


def test_ignored_site_settings(sites, monkeypatch):
    monkeypatch.setattr(settings, "debug", True)
    # DEBUG differs from the process's, an empty value counts as unset;
    # per-site keys are never "ignored".
    assert site_env.ignored_site_settings("a.example") == ["DEBUG"]
    monkeypatch.setattr(settings, "debug", False)
    assert site_env.ignored_site_settings("a.example") == []
    assert site_env.ignored_site_settings("b.example") == []


def test_the_placeholder_is_refused_outside_debug_only_where_it_would_sign(sites, monkeypatch):
    from grunt.config import DEFAULT_SECRET_KEY

    monkeypatch.setattr(settings, "secret_key", DEFAULT_SECRET_KEY)
    monkeypatch.setattr(settings, "debug", False)
    # Sites with their own key need no process-wide one.
    assert site_env.secret_key("a.example") == ENVS["a.example"]["SECRET_KEY"]
    monkeypatch.setattr(site_manager, "get_sites", lambda: ["a.example", "b.example"])
    site_env.check_secret_keys()

    # A site without one would sign with the placeholder.
    with pytest.raises(RuntimeError, match="plain.example"):
        site_env.secret_key("plain.example")
    monkeypatch.setattr(site_manager, "get_sites", lambda: ["a.example", "plain.example"])
    with pytest.raises(RuntimeError, match="plain.example"):
        site_env.check_secret_keys()

    monkeypatch.setattr(settings, "debug", True)
    assert site_env.secret_key("plain.example") == DEFAULT_SECRET_KEY


def test_health_warns_of_a_site_env_others_can_read(tmp_path, monkeypatch):
    from grunt.monitoring import health

    (tmp_path / "a.example").mkdir()
    env = tmp_path / "a.example" / ".env"
    env.write_text("SECRET_KEY=x\n")
    monkeypatch.setattr(site_manager, "_sites_dir", tmp_path)
    with _as("a.example"):
        env.chmod(0o644)
        [warning] = health._env_mode_row("Configuration")
        assert warning["value"] == "644"
        env.chmod(0o600)
        assert health._env_mode_row("Configuration") == []
