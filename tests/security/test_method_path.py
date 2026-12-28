"""A method path names code of the framework or of a loaded app. Anything else
is a 404 that imports nothing: a guest used to be able to run any module's
top-level code by asking for ``/api/v1/method/<module>.x``."""

import sys

import pytest

from grunt.api.method_roots import is_method_path
from grunt.apps.manifest import package_roots
from grunt.testkit import write_app_manifest

M = "/api/v1/method"


@pytest.mark.parametrize(
    "path",
    [
        "%2e%2e/%2e%2e/etc/passwd",
        "..%2f..%2fetc/passwd",
        ".x",
        "grunt..x",
        "grunt.",
        "grunt",
        "os.system",
        "this.x",
        "nosuch.method",
    ],
)
async def test_a_foreign_or_malformed_path_is_not_found(client, path):
    for verb in ("GET", "POST"):
        assert (await client.request(verb, f"{M}/{path}")).status_code == 404


async def test_a_foreign_module_is_not_imported(client):
    sys.modules.pop("this", None)
    await client.get(f"{M}/this.x")
    assert "this" not in sys.modules


def test_only_dotted_names_under_a_known_root():
    assert is_method_path("grunt.auth.user_api.login_api")
    assert not is_method_path("grunt.auth/../x.y")
    assert not is_method_path("gruntx.auth.login")
    assert not is_method_path("")


def test_an_app_may_keep_its_code_in_packages_named_otherwise(tmp_path):
    app_dir = tmp_path / "demo_app"
    app_dir.mkdir()
    write_app_manifest(app_dir, modules=["custom_pkg", "other/cards"])
    assert package_roots(app_dir) == {"demo_app", "custom_pkg", "other"}


async def test_a_module_that_is_not_there_is_not_found(client):
    assert (await client.get(f"{M}/grunt.nosuch.method")).status_code == 404
