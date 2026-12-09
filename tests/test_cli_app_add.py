"""``grunt app add`` and ``grunt doctype scaffold`` flags build an app's parts."""

import json

import pytest
from click.testing import CliRunner

from grunt.apps.manifest import module_names, read_manifest
from grunt.cli.app import app_add_group
from grunt.cli.doctype import doctype_scaffold
from grunt.site.manager import site_manager
from grunt.utils.boilerplate import _create_app_boilerplate

HOOKS = {
    "app_name": "demo",
    "title": "Демо",
    "description": "",
    "author": "T",
    "email": "t@example.com",
    "icon": "package",
    "module": "demo",
}


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    apps = tmp_path / "apps"
    _create_app_boilerplate(apps, HOOKS, no_git=True)
    monkeypatch.setattr(site_manager, "bench_dir", tmp_path)
    return apps / "demo"


def _add(*args):
    return CliRunner().invoke(app_add_group, [*args, "--app", "demo"])


def test_add_frontend_replaces_jsconfig(app_dir):
    assert (app_dir / "jsconfig.json").exists()
    result = _add("frontend")
    assert result.exit_code == 0, result.output
    tsconfig = (app_dir / "tsconfig.json").read_text()
    assert '"extends": "../grunt/tsconfig.json"' in tsconfig
    assert '"demo/**/*.js"' in tsconfig
    assert not (app_dir / "jsconfig.json").exists()
    assert (app_dir / "desk").is_dir()
    # Again: kept, nothing written.
    result = _add("frontend")
    assert result.exit_code == 0 and "Nothing to do" in result.output


def test_add_api(app_dir):
    result = _add("api")
    assert result.exit_code == 0, result.output
    api = (app_dir / "demo" / "api.py").read_text()
    assert '@whitelist(method="GET")' in api and "/api/v1/method/demo.api." in api
    compile(api, "api.py", "exec")
    result = _add("api")
    assert result.exit_code != 0 and "--force" in result.output


def test_add_file_source(app_dir):
    result = _add(
        "file-source", "scanner", "--label", "Зі сканера", "--icon", "scan-line", "--wide"
    )
    assert result.exit_code == 0, result.output
    source = (app_dir / "file_sources" / "scanner.ts").read_text()
    assert "import { ScanLine } from '@lucide/vue'" in source
    assert "label: 'Зі сканера'" in source
    assert "  icon: ScanLine,\n  wide: true,\n  // Offer" in source
    assert "import('../desk/ScannerDialog.vue')" in source
    dialog = (app_dir / "desk" / "ScannerDialog.vue").read_text()
    assert "defineProps<FileSourceProps>()" in dialog
    assert "{{ t('Cancel') }}" in dialog
    spec = (app_dir / "desk" / "ScannerDialog.spec.ts").read_text()
    assert "import ScannerDialog from './ScannerDialog.vue'" in spec
    assert (app_dir / "tsconfig.json").exists()
    # Without --wide: no line at all.
    assert _add("file-source", "camera", "--label", "X").exit_code == 0
    camera = (app_dir / "file_sources" / "camera.ts").read_text()
    assert "  icon: FilePlus,\n  // Offer" in camera


@pytest.mark.parametrize(
    ("args", "word"),
    [
        (["file-source", "Bad-Name", "--label", "X"], "snake_case"),
        (["file-source", "ok", "--label", " "], "--label"),
        (["file-source", "ok", "--label", "X", "--icon", "1bad"], "Lucide"),
    ],
)
def test_add_file_source_rejects(app_dir, args, word):
    result = _add(*args)
    assert result.exit_code != 0
    assert word in result.output


def test_add_unknown_app(app_dir):
    result = CliRunner().invoke(app_add_group, ["api", "--app", "nope"])
    assert result.exit_code != 0 and "--app" in result.output


def _scaffold(*args):
    return CliRunner().invoke(doctype_scaffold, [*args, "--app", "demo"])


def test_scaffold_singleton_with_fields(app_dir):
    result = _scaffold(
        "DemoSettings",
        "--singleton",
        "--label",
        "Налаштування демо",
        "--field",
        "agent_port:Int:Порт агента",
        "--field",
        "installer_url:Data",
    )
    assert result.exit_code == 0, result.output
    meta = json.loads(
        (app_dir / "demo" / "doctypes" / "DemoSettings" / "DemoSettings.json").read_text()
    )
    assert meta["is_singleton"] is True
    assert meta["label"] == "Налаштування демо"
    assert meta["fields"] == [
        {"fieldname": "agent_port", "label": "Порт агента", "fieldtype": "Int"},
        {"fieldname": "installer_url", "label": "Installer url", "fieldtype": "Data"},
    ]
    controller = (app_dir / "demo" / "doctypes" / "DemoSettings" / "DemoSettings.py").read_text()
    assert "agent_port" in controller


def test_scaffold_singleton_has_no_name_field(app_dir):
    result = _scaffold("DemoSettings", "--singleton")
    assert result.exit_code == 0, result.output
    meta = json.loads(
        (app_dir / "demo" / "doctypes" / "DemoSettings" / "DemoSettings.json").read_text()
    )
    assert meta["fields"] == []


@pytest.mark.parametrize(
    ("spec", "word"),
    [("port", "NAME:TYPE"), ("Port:Int", "snake_case"), ("port:Integer", "unknown field type")],
)
def test_scaffold_rejects_bad_field(app_dir, spec, word):
    result = _scaffold("Demo", "--field", spec)
    assert result.exit_code != 0
    assert word in result.output
    assert not (app_dir / "demo" / "doctypes" / "Demo").exists()


def test_scaffold_child(app_dir):
    result = _scaffold("DemoLine", "--child", "--field", "qty:Int")
    assert result.exit_code == 0, result.output
    meta = json.loads((app_dir / "demo" / "doctypes" / "DemoLine" / "DemoLine.json").read_text())
    assert meta["is_child"] is True
    assert "is_singleton" not in meta


def test_scaffold_child_and_singleton_conflict(app_dir):
    result = _scaffold("DemoLine", "--child", "--singleton")
    assert result.exit_code != 0 and "--child" in result.output


def test_scaffold_new_module_needs_the_flag(app_dir):
    result = _scaffold("DemoCard", "--module", "cards")
    assert result.exit_code != 0 and "--create-module" in result.output
    assert not (app_dir / "demo" / "cards").exists()

    result = _scaffold("DemoCard", "--module", "cards", "--create-module")
    assert result.exit_code == 0, result.output
    module = app_dir / "demo" / "cards"
    assert (module / "__init__.py").exists()
    assert (module / "doctypes" / "__init__.py").exists()
    meta = json.loads((module / "doctypes" / "DemoCard" / "DemoCard.json").read_text())
    assert meta["module"] == "cards"


def test_scaffold_module_found_once_listed(app_dir):
    from grunt.cli.doctype import _find_doctype_json

    result = _scaffold("DemoCard", "--module", "cards", "--create-module")
    # An install registers the listed modules only - the CLI says so ...
    assert "[tool.grunt].modules" in result.output
    assert _find_doctype_json("DemoCard") is None

    # ... and, listed, finds the DocType there like the install does.
    pyproject = app_dir / "pyproject.toml"
    text = pyproject.read_text()
    assert "[tool.grunt]" in text
    pyproject.write_text(
        text.replace("[tool.grunt]", '[tool.grunt]\nmodules = ["demo", "demo/cards"]')
    )
    found = _find_doctype_json("DemoCard")
    assert found is not None and found[1] == "demo"
    result = _scaffold("DemoCard2", "--module", "cards")
    assert result.exit_code == 0 and "[tool.grunt].modules" not in result.output
    # Uninstall and workspace seeding match the DocType's module to the entry.
    meta = json.loads(found[0].read_text())
    assert meta["module"] in module_names(read_manifest(app_dir)["modules"])

    # Listed: only the nested module - the app's own package is not.
    pyproject.write_text(text.replace("[tool.grunt]", '[tool.grunt]\nmodules = ["demo/cards"]'))
    result = _scaffold("DemoTop")
    assert result.exit_code == 0 and 'add "demo" to [tool.grunt].modules' in result.output
