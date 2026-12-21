"""The doctype_registry proxy undoes a patch on the registry it was set on (#503)."""

import pytest

from grunt.metadata.registry import _registries, doctype_registry, get_registry
from grunt.site.manager import current_site


@pytest.fixture
def two_sites():
    token = current_site.set("proxy-site-a.test")
    yield "proxy-site-a.test", "proxy-site-b.test"
    current_site.reset(token)
    _registries.pop("proxy-site-a.test", None)
    _registries.pop("proxy-site-b.test", None)


def _on_instance(site: str, name: str) -> bool:
    return name in vars(get_registry(site))


def test_monkeypatch_undo_after_site_switch_hits_patched_registry(two_sites):
    site_a, site_b = two_sites
    mp = pytest.MonkeyPatch()

    async def fake_list_all():
        return []

    mp.setattr(doctype_registry, "list_all", fake_list_all)
    assert _on_instance(site_a, "list_all")

    # Teardown under another site, as when a site fixture was torn down first.
    token = current_site.set(site_b)
    try:
        mp.undo()
    finally:
        current_site.reset(token)

    assert not _on_instance(site_a, "list_all")
    assert not _on_instance(site_b, "list_all")


def test_delattr_without_proxy_setattr_uses_current_registry(two_sites):
    site_a, _ = two_sites
    reg = get_registry(site_a)
    vars(reg)["custom_flag"] = True  # set directly, not through the proxy
    del doctype_registry.custom_flag
    assert not _on_instance(site_a, "custom_flag")


def test_mock_patch_undo_after_site_switch(two_sites):
    from unittest import mock

    site_a, site_b = two_sites
    patcher = mock.patch.object(doctype_registry, "get", lambda name: None)
    patcher.start()
    assert _on_instance(site_a, "get")
    token = current_site.set(site_b)
    try:
        patcher.stop()
    finally:
        current_site.reset(token)
    assert not _on_instance(site_a, "get")
