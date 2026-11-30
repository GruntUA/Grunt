"""`grunt test`: the framework and every app run in their own pytest session."""

import importlib
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from grunt.testkit import write_app_manifest

# grunt.cli re-exports the `test` command under the module's own name
cli_test = importlib.import_module("grunt.cli.test")


def _bench(tmp_path):
    apps = tmp_path / "apps"
    (apps / "grunt" / "tests").mkdir(parents=True)
    (apps / "grunt" / "tests" / "test_core.py").write_text("")
    shop = apps / "shop"
    (shop / "tests").mkdir(parents=True)
    write_app_manifest(shop)
    (shop / "tests" / "test_shop.py").write_text("")
    dt = shop / "shop" / "doctypes" / "Order" / "tests"
    dt.mkdir(parents=True)
    (dt / "test_order.py").write_text("")
    (shop / "node_modules" / "x").mkdir(parents=True)
    (shop / "node_modules" / "x" / "test_vendor.py").write_text("")
    empty = apps / "letter"
    empty.mkdir()
    write_app_manifest(empty)
    return tmp_path


def test_paths(tmp_path):
    shop = _bench(tmp_path) / "apps" / "shop"
    assert cli_test._test_paths(shop, None) == [shop]
    assert cli_test._test_paths(shop, "Order") == [shop / "shop" / "doctypes" / "Order" / "tests"]
    assert cli_test._test_paths(tmp_path / "apps" / "letter", None) == []

    only_vendor = tmp_path / "apps" / "vendor_only"
    (only_vendor / "node_modules").mkdir(parents=True)
    (only_vendor / "node_modules" / "test_x.py").write_text("")
    assert cli_test._test_paths(only_vendor, None) == []


@pytest.fixture
def bench(tmp_path, monkeypatch):
    root = _bench(tmp_path)
    monkeypatch.setattr(cli_test, "site_manager", SimpleNamespace(bench_dir=root))
    return root


def test_one_session_per_app(bench, monkeypatch):
    calls = []

    def fake_run(cmd, cwd):
        calls.append((cmd[1:], cwd))
        return SimpleNamespace(returncode=1 if cwd.endswith("shop") else 0)

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: "/bin/pytest")
    result = CliRunner().invoke(cli_test.test, ["-q"])

    assert result.exit_code == 1, result.output  # shop failed
    assert calls == [
        (["-q"], str(bench / "apps" / "grunt")),
        (["-q"], str(bench / "apps" / "shop")),
    ]
    assert "✗ shop" in result.output and "✓ grunt" in result.output


def test_doctype_runs_only_its_tests(bench, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, cwd: calls.append((cmd[1:], cwd)) or SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr("shutil.which", lambda name: "/bin/pytest")
    result = CliRunner().invoke(cli_test.test, ["shop", "--doctype", "Order", "-q"])

    assert result.exit_code == 0, result.output
    assert calls == [(["shop/doctypes/Order/tests", "-q"], str(bench / "apps" / "shop"))]


def _with_specs(bench):
    desk = bench / "apps" / "shop" / "desk"
    desk.mkdir()
    (desk / "Panel.spec.ts").write_text("")
    vendored = bench / "apps" / "shop" / "desk" / "node_modules" / "x"
    vendored.mkdir(parents=True)
    (vendored / "x.spec.ts").write_text("")
    (bench / "apps" / "grunt" / "frontend").mkdir()
    (bench / "apps" / "grunt" / "frontend" / "a.spec.ts").write_text("")
    return bench / "apps" / "shop"


def test_spec_files(bench):
    shop = _with_specs(bench)
    assert cli_test._spec_files(shop) == [shop / "desk" / "Panel.spec.ts"]
    assert cli_test._spec_files(bench / "apps" / "letter") == []


def test_app_specs_run_on_framework_vitest(bench, monkeypatch):
    _with_specs(bench)
    calls = []

    def fake_run(cmd, cwd, env=None):
        calls.append((cmd, cwd, (env or {}).get("GRUNT_TEST_APP")))
        return SimpleNamespace(returncode=1 if env else 0)

    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    result = CliRunner().invoke(cli_test.test, ["shop", "-q"])

    assert result.exit_code == 1, result.output  # vitest failed
    framework = str(bench / "apps" / "grunt")
    assert calls == [
        (["/bin/pytest", "-q"], str(bench / "apps" / "shop"), None),
        (["/bin/npx", "vitest", "run"], framework, "shop"),
    ]
    assert "✓ shop" in result.output and "✗ shop (vitest)" in result.output

    # --doctype runs only that DocType's pytest tests.
    calls.clear()
    CliRunner().invoke(cli_test.test, ["shop", "--doctype", "Order"])
    assert [c[2] for c in calls] == [None]


def test_changed_app_frontend_runs_related_specs(bench, monkeypatch):
    shop = _with_specs(bench)
    (shop / ".git").mkdir()
    panel = shop / "desk" / "Panel.vue"
    panel.write_text("")
    monkeypatch.setattr(cli_test, "changed_files", lambda repo, base: [panel])
    calls = []
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, cwd, env=None: (
            calls.append((cmd, cwd, (env or {}).get("GRUNT_TEST_APP")))
            or SimpleNamespace(returncode=0)
        ),
    )
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    result = CliRunner().invoke(cli_test.test, ["shop", "--changed"])

    assert result.exit_code == 0, result.output
    assert calls == [
        (
            ["/bin/npx", "vitest", "related", "--run", "--passWithNoTests", str(panel)],
            str(bench / "apps" / "grunt"),
            "shop",
        )
    ]


def test_exit_code_keeps_signal_deaths():
    """A run killed by a signal has a negative returncode - max() hid it."""
    assert cli_test._exit_code([0, 0]) == 0
    assert cli_test._exit_code([0, -9]) == 9
    assert cli_test._exit_code([]) == 0


def test_killed_vitest_fails_the_run(bench, monkeypatch):
    _with_specs(bench)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, cwd, env=None: SimpleNamespace(returncode=-9 if env else 0),
    )
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    result = CliRunner().invoke(cli_test.test, ["shop", "-q"])
    assert result.exit_code != 0, result.output


def test_changed_framework_frontend_without_vitest_fails(bench, monkeypatch):
    """No vitest for the framework's changed specs: an error, not a silent pass."""
    _with_specs(bench)
    grunt = bench / "apps" / "grunt"
    (grunt / ".git").mkdir()
    spec = grunt / "frontend" / "a.spec.ts"
    monkeypatch.setattr(cli_test, "changed_files", lambda repo, base: [spec])
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(returncode=0))
    monkeypatch.setattr("shutil.which", lambda name: None)
    result = CliRunner().invoke(cli_test.test, ["grunt", "--changed"])
    assert result.exit_code == 1, result.output
    assert "vitest not found" in result.output
