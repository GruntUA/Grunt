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


def _under(site: str, fn) -> None:
    token = current_site.set(site)
    try:
        fn()
    finally:
        current_site.reset(token)


def _patch_both_sites(site_a: str, site_b: str) -> tuple[pytest.MonkeyPatch, pytest.MonkeyPatch]:
    mp_a, mp_b = pytest.MonkeyPatch(), pytest.MonkeyPatch()
    _under(site_a, lambda: mp_a.setattr(doctype_registry, "list_all", lambda: "a"))
    _under(site_b, lambda: mp_b.setattr(doctype_registry, "list_all", lambda: "b"))
    assert get_registry(site_a).list_all() == "a"
    assert get_registry(site_b).list_all() == "b"
    return mp_a, mp_b


@pytest.mark.parametrize("teardown_site", ["b", "elsewhere"])
def test_overlapping_patches_undone_newest_first(two_sites, teardown_site):
    site_a, site_b = two_sites
    mp_a, mp_b = _patch_both_sites(site_a, site_b)
    where = site_b if teardown_site == "b" else "proxy-site-c.test"
    _under(where, mp_b.undo)
    assert _on_instance(site_a, "list_all")
    assert not _on_instance(site_b, "list_all")
    _under(where, mp_a.undo)
    assert not _on_instance(site_a, "list_all")
    _registries.pop("proxy-site-c.test", None)


def test_overlapping_patches_undone_oldest_first(two_sites):
    site_a, site_b = two_sites
    mp_a, mp_b = _patch_both_sites(site_a, site_b)
    _under(site_a, mp_a.undo)
    assert not _on_instance(site_a, "list_all")
    assert _on_instance(site_b, "list_all")
    _under(site_b, mp_b.undo)
    assert not _on_instance(site_b, "list_all")
    assert not doctype_registry._set_on
