"""``grunt app create`` scaffolds an app the bench can install and lint."""

import json
import tomllib

from grunt.apps.manifest import read_manifest
from grunt.utils.boilerplate import _create_app_boilerplate

HOOKS = {
    "app_name": "test_app",
    "title": "Test App",
    "description": "Test App — Grunt app",
    "author": "Tester",
    "email": "t@example.com",
    "icon": "package",
    "module": "core",
}


def test_create_app_scaffolding(tmp_path):
    _create_app_boilerplate(tmp_path, HOOKS, no_git=True)
    app_dir = tmp_path / "test_app"

    assert not (app_dir / "app.json").exists()
    manifest = read_manifest(app_dir)
    assert manifest["name"] == "test_app"
    assert manifest["title"] == "Test App"
    assert manifest["author"] == "Tester"
    assert manifest["email"] == "t@example.com"
    assert manifest["modules"] == ["core"]

    # Fixture files use the {doctype, records} shape the fixture loader reads.
    workspace = json.loads((app_dir / "core" / "fixtures" / "00_workspace.json").read_text())
    assert workspace["doctype"] == "AppMenu"
    assert [r["name"] for r in workspace["records"]] == ["test_app"]
    assert workspace["records"][0]["items"] == []

    project = tomllib.loads((app_dir / "pyproject.toml").read_text())
    assert project["project"]["name"] == "test_app"
    assert project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["core"]
    # Only vX.Y.Z tags give the version, like `grunt release`.
    raw = project["tool"]["hatch"]["version"]["raw-options"]
    assert raw["fallback_version"] == "0.0.0"
    assert raw["scm"]["git"]["describe_command"][-2:] == ["--match", "v[0-9]*"]

    pyright = json.loads((app_dir / "pyrightconfig.json").read_text())
    assert pyright["include"] == ["core", "tests"]

    for rel in ("install.py", "core/hooks.py", "core/routes.py", "core/doctypes"):
        assert (app_dir / rel).exists(), rel
    assert (app_dir / "tests" / "conftest.py").exists()
    # Lint-clean as generated: no unused imports in the commented examples.
    assert "\nfrom typing" not in (app_dir / "core" / "hooks.py").read_text()


# Flags: `grunt app create` asks nothing without a terminal (CliRunner's stdin
# is not one) - the flags and the defaults decide.


def _create(tmp_path, *args):
    from click.testing import CliRunner

    from grunt.cli.app import create_app

    return CliRunner().invoke(create_app, ["demo_app", "--dest", str(tmp_path), "--no-git", *args])


def test_create_app_flags_without_terminal(tmp_path):
    result = _create(
        tmp_path,
        "--title",
        "Демо",
        "--description",
        "Опис",
        "--author",
        "Tester",
        "--email",
        "t@example.com",
        "--icon",
        "scan-line",
        "--depends-on",
        "letter,hrm",
        "--depends-on",
        "letter",
        "--required-grunt",
        ">=0.27",
    )
    assert result.exit_code == 0, result.output
    assert "Aborted" not in result.output
    app_dir = tmp_path / "demo_app"
    manifest = read_manifest(app_dir)
    assert manifest["title"] == "Демо"
    assert manifest["description"] == "Опис"
    assert manifest["depends_on"] == ["letter", "hrm"]
    assert manifest["required_grunt"] == ">=0.27"
    workspace = json.loads((app_dir / "demo_app" / "fixtures" / "00_workspace.json").read_text())
    assert workspace["records"][0]["icon"] == "scan-line"
    conftest = (app_dir / "tests" / "conftest.py").read_text()
    assert 'make_app_fixtures(Path(__file__).parent.parent, "demo_app")' in conftest


def test_create_app_defaults(tmp_path, monkeypatch):
    import grunt.utils.boilerplate as bp

    monkeypatch.setattr(
        bp, "_git_config", lambda key: {"user.name": "Git User", "user.email": "g@example.com"}[key]
    )
    monkeypatch.setattr("grunt.version.framework_version", lambda: "0.26.1.dev1+gabc")
    result = _create(tmp_path)
    assert result.exit_code == 0, result.output
    manifest = read_manifest(tmp_path / "demo_app")
    assert manifest["title"] == "Demo App"
    assert manifest["author"] == "Git User"
    assert manifest["email"] == "g@example.com"
    assert manifest["required_grunt"] == ">=0.26"
    assert manifest["depends_on"] == []


def test_create_app_any_framework(tmp_path):
    result = _create(tmp_path, "--author", "T", "--email", "t@example.com", "--required-grunt", "")
    assert result.exit_code == 0, result.output
    assert "required_grunt" not in (tmp_path / "demo_app" / "pyproject.toml").read_text()


def test_create_app_rejects_bad_values(tmp_path, monkeypatch):
    import grunt.utils.boilerplate as bp

    monkeypatch.setattr(bp, "_git_config", lambda key: "")
    # No author anywhere: a clear error, not a prompt that aborts.
    result = _create(tmp_path, "--email", "t@example.com")
    assert result.exit_code == 1
    assert "--author" in result.output
    for args, word in (
        (["--author", "T", "--email", "nope"], "--email"),
        (["--author", "T", "--email", "t@example.com", "--module", "Bad-Name"], "--module"),
        (["--author", "T", "--email", "t@example.com", "--depends-on", "Bad-App"], "--depends-on"),
        (
            ["--author", "T", "--email", "t@example.com", "--required-grunt", "0.27+"],
            "--required-grunt",
        ),
    ):
        result = _create(tmp_path, *args)
        assert result.exit_code == 1, args
        assert word in result.output, (args, result.output)
    assert not (tmp_path / "demo_app").exists()
