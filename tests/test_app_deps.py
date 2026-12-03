"""Bench apps' Python dependencies are installed as editable packages."""

from grunt.apps import deps


def _bench(tmp_path):
    layout = [("grunt", True), ("inventory", True), ("letter", False), ("hrm", True)]
    for name, has_pyproject in layout:
        (tmp_path / name).mkdir()
        if has_pyproject:
            (tmp_path / name / "pyproject.toml").write_text("[project]\n")
    return tmp_path


def test_only_app_packages_are_selected(tmp_path):
    apps = _bench(tmp_path)
    assert [d.name for d in deps.app_packages(apps)] == ["hrm", "inventory"]
    assert [d.name for d in deps.app_packages(apps, ["inventory"])] == ["inventory"]


def test_install_runs_one_editable_install(tmp_path, monkeypatch):
    apps = _bench(tmp_path)
    calls = []
    monkeypatch.setattr(deps, "uv_binary", lambda: "/bin/uv")
    monkeypatch.setattr(deps.subprocess, "run", lambda cmd, check: calls.append(cmd))
    assert deps.install_app_packages(apps) == ["hrm", "inventory"]
    [cmd] = calls
    assert cmd[cmd.index("-e") :] == ["-e", str(apps / "hrm"), "-e", str(apps / "inventory")]
    assert "--upgrade-package" not in cmd


def test_nothing_to_install(tmp_path, monkeypatch):
    (tmp_path / "letter").mkdir()

    def fail(*_a, **_k):
        raise AssertionError("nothing should be installed")

    monkeypatch.setattr(deps.subprocess, "run", fail)
    assert deps.install_app_packages(tmp_path) == []


def test_version_changes_name_old_and_new():
    before = {"fastapi": "0.120.1", "old-lib": "1.0", "same": "2.0"}
    after = {"fastapi": "0.121.0", "new-lib": "3.1", "same": "2.0"}
    assert deps.version_changes(before, after) == [
        "fastapi 0.120.1 → 0.121.0",
        "+ new-lib 3.1",
        "- old-lib 1.0",
    ]


def test_installed_versions_reads_this_environment():
    from importlib.metadata import version

    versions = deps.installed_versions()
    assert versions["click"] == version("click")
    assert "grunt" in versions
