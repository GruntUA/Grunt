"""
Grunt App Boilerplate Generator.

Scaffolds a new Grunt application. Every answer has a flag of
``grunt app create``; a question is asked only for what the flags leave out,
and never without a terminal (or with ``--yes``) - then the defaults apply.
"""

import email.headerregistry
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

import click
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

from grunt.utils.codegen import render_template

# Validation


def is_valid_app_name(name: str) -> bool:
    """App name must be snake_case and start with a letter."""
    return bool(re.match(r"^[a-z][a-z0-9_]*$", name))


def is_valid_email(addr: str) -> bool:
    """Validate email address format."""
    try:
        email.headerregistry.Address(addr_spec=addr)
        return "@" in addr
    except Exception:
        return False


# Public entry point


def make_boilerplate(
    dest: Path,
    app_name: str,
    no_git: bool = False,
    *,
    title: str | None = None,
    description: str | None = None,
    author: str | None = None,
    email: str | None = None,
    icon: str | None = None,
    module: str | None = None,
    depends_on: list[str] | None = None,
    required_grunt: str | None = None,
    assume_yes: bool = False,
) -> None:
    """Create a new Grunt app at dest/app_name.

    Values given here are taken as is; the rest are asked - or, with
    *assume_yes* or without a terminal, take their defaults (author and email
    from ``git config``).
    """
    if not is_valid_app_name(app_name):
        _fail(
            "the app name must be snake_case "
            "(lowercase letters, digits and underscores only; starting with a letter)."
        )

    interactive = not assume_yes and sys.stdin.isatty()
    hooks = _get_user_inputs(
        app_name,
        ask_git=not no_git,
        interactive=interactive,
        given={
            "title": title,
            "description": description,
            "author": author,
            "email": email,
            "icon": icon,
            "module": module,
        },
    )
    hooks["depends_on"] = _split_names(depends_on or [])
    hooks["required_grunt"] = _required_grunt(required_grunt)
    _create_app_boilerplate(dest, hooks, no_git=no_git)


def _fail(message: str) -> NoReturn:
    click.echo(f"Error: {message}", err=True)
    raise SystemExit(1)


def _split_names(values: list[str]) -> list[str]:
    """``--depends-on a,b --depends-on c`` -> [a, b, c], validated."""
    names = [n.strip() for v in values for n in v.split(",") if n.strip()]
    bad = [n for n in names if not is_valid_app_name(n)]
    if bad:
        _fail(f"not an app name in --depends-on: {', '.join(bad)}")
    return list(dict.fromkeys(names))


def _required_grunt(spec: str | None) -> str:
    """The given specifier (checked), or ``>=<major>.<minor>`` of this framework."""
    if spec is None:
        from grunt.version import framework_version

        v = Version(framework_version())
        return f">={v.major}.{v.minor}"
    spec = spec.strip()
    if spec:
        try:
            SpecifierSet(spec)
        except InvalidSpecifier:
            _fail(f"invalid --required-grunt {spec!r} (e.g. '>=0.27')")
    return spec


def _git_config(key: str) -> str:
    try:
        out = subprocess.run(
            ["git", "config", "--get", key], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return ""
    return out.stdout.strip()


# Questions


def _prompt_validated(
    prompt_text: str, validator, error_msg: str, default: str | None = None
) -> str:
    """Re-prompt until the value passes validation."""
    while True:
        value = (
            click.prompt(prompt_text, default=default)
            if default is not None
            else click.prompt(prompt_text)
        )
        if validator(value):
            return value
        click.echo(f"  ! {error_msg}", err=True)


def _is_snake(value: str) -> bool:
    return bool(re.match(r"^[a-z][a-z0-9_]*$", value))


def _get_user_inputs(
    app_name: str,
    ask_git: bool = True,
    *,
    interactive: bool = True,
    given: dict[str, str | None] | None = None,
) -> dict:
    """The app's answers: the given ones, the rest asked or defaulted."""
    given = {k: v for k, v in (given or {}).items() if v is not None}  # flags set

    def answer(
        key: str,
        text: str,
        default: str | None,
        validator=lambda v: bool(v.strip()),
        error: str = "The value cannot be empty.",
        flag: str | None = None,
    ) -> str:
        if key in given:
            value = given[key] or ""
        elif interactive:
            return _prompt_validated(text, validator, error, default)
        else:
            value = default or ""
        if not validator(value):
            _fail(f"--{flag or key}: {error}")
        return value

    if interactive:
        click.echo(f"\n  New Grunt app: {app_name}\n")

    title = answer("title", "Title", app_name.replace("_", " ").title())
    description = answer(
        "description", "Description", f"{title} — Grunt app", validator=lambda v: True
    )
    author = answer(
        "author",
        "Author (name or organization)",
        _git_config("user.name") or None,
        error="The author cannot be empty (or set git config user.name).",
    )
    email = answer(
        "email",
        "Author email",
        _git_config("user.email") or None,
        validator=is_valid_email,
        error="Invalid email format (or set git config user.email).",
    )
    icon = answer("icon", "Icon (Lucide name, lucide.dev/icons)", "package")
    module = answer(
        "module",
        "Module name (snake_case)",
        app_name,
        validator=_is_snake,
        error="The module name must be snake_case.",
    )
    use_git = ask_git and (
        click.confirm("\nInitialize a git repository?", default=True) if interactive else True
    )

    return {
        "app_name": app_name,
        "title": title,
        "description": description,
        "author": author,
        "email": email,
        "icon": icon,
        "module": module,
        "use_git": use_git,
    }


# Directory scaffold


def _create_app_boilerplate(dest: Path, hooks: dict, no_git: bool = False) -> None:
    """Build the full app directory structure."""
    app_name: str = hooks["app_name"]
    module: str = hooks["module"]
    app_dir = dest / app_name

    if app_dir.exists():
        click.echo(f"Error: directory '{app_dir}' already exists.", err=True)
        raise SystemExit(1)

    # Create directories
    for subdir in [
        app_dir / module / "doctypes",
        app_dir / module / "fixtures",
        app_dir / module / "templates",
    ]:
        subdir.mkdir(parents=True)

    # Write files
    _write_install_py(app_dir, hooks)
    _write_readme(app_dir, hooks)
    _write_gitignore(app_dir)
    _write_module_init(app_dir, module, hooks)
    _write_hooks_py(app_dir, module, hooks)
    _write_tasks_py(app_dir, module, hooks)
    _write_routes_py(app_dir, module, hooks)
    _write_doctypes_init(app_dir, module)
    _write_fixtures_init(app_dir, module)
    _write_workspace_fixture(app_dir, module, hooks)
    _write_jsconfig(app_dir, module)
    _write_types_dts(app_dir, module)
    _write_pyproject(app_dir, module, hooks)
    _write_pyrightconfig(app_dir, module)
    _write_tests(app_dir, hooks)

    # Git
    if not no_git and hooks.get("use_git", True):
        _init_git(app_dir)

    # Summary
    click.echo(f"\n✓ App '{app_name}' created in {app_dir}/")
    click.echo("\nStructure:")
    for p in sorted(app_dir.rglob("*")):
        if not p.is_dir() and ".git" not in str(p):
            rel = p.relative_to(app_dir.parent)
            click.echo(f"  {rel}")

    click.echo("\nNext steps:")
    click.echo(f"  grunt app install {app_name}")
    click.echo("  grunt serve")


# File writers


def _write_install_py(app_dir: Path, h: dict) -> None:
    (app_dir / "install.py").write_text(
        render_template("app/install.py.jinja", h),
    )


def _write_readme(app_dir: Path, h: dict) -> None:
    (app_dir / "README.md").write_text(
        render_template("app/README.md.jinja", h),
    )


def _write_gitignore(app_dir: Path) -> None:
    (app_dir / ".gitignore").write_text(
        render_template("app/.gitignore.jinja", {}),
    )


def _write_module_init(app_dir: Path, module: str, h: dict) -> None:
    (app_dir / module / "__init__.py").write_text(
        f'''"""Module {module} for {h["title"]}."""\n''',
    )


def _write_hooks_py(app_dir: Path, module: str, h: dict) -> None:
    (app_dir / module / "hooks.py").write_text(
        render_template("app/hooks.py.jinja", h),
    )


def _write_tasks_py(app_dir: Path, module: str, h: dict) -> None:
    (app_dir / module / "tasks.py").write_text(
        render_template("app/tasks.py.jinja", h),
    )


def _write_routes_py(app_dir: Path, module: str, h: dict) -> None:
    (app_dir / module / "routes.py").write_text(
        render_template("app/routes.py.jinja", h),
    )


def _write_doctypes_init(app_dir: Path, module: str) -> None:
    (app_dir / module / "doctypes" / "__init__.py").write_text("")


def _write_fixtures_init(app_dir: Path, module: str) -> None:
    (app_dir / module / "fixtures" / "__init__.py").write_text("")


def _write_workspace_fixture(app_dir: Path, module: str, h: dict) -> None:
    data = {
        "doctype": "AppMenu",
        "records": [
            {
                "name": h["app_name"],
                "label": h["title"],
                "icon": h["icon"],
                "description": h["description"],
                "items": [],
            }
        ],
    }
    (app_dir / module / "fixtures" / "00_workspace.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
    )


def _write_jsconfig(app_dir: Path, module: str) -> None:
    (app_dir / "jsconfig.json").write_text(
        render_template("app/jsconfig.json.jinja", {"module": module}),
    )


def _write_types_dts(app_dir: Path, module: str) -> None:
    (app_dir / module / "types.d.ts").write_text(
        render_template("app/types.d.ts.jinja", {}),
    )


def _write_pyproject(app_dir: Path, module: str, h: dict) -> None:
    def q(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    modules = "" if module == h["app_name"] else f"modules = [{q(module)}]\n"
    spec = h.get("required_grunt") or ""
    required = (
        "# The framework versions this app runs on (an app loads only on them).\n"
        f"required_grunt = {q(spec)}\n"
        if spec
        else ""
    )
    (app_dir / "pyproject.toml").write_text(
        "[build-system]\n"
        'requires = ["hatchling", "hatch-vcs"]\n'
        'build-backend = "hatchling.build"\n\n'
        "[project]\n"
        f"name = {q(h['app_name'])}\n"
        "# From git tags vX.Y.Z (grunt release).\n"
        'dynamic = ["version"]\n'
        f"description = {q(h['description'])}\n"
        f"authors = [{{ name = {q(h['author'])}, email = {q(h['email'])} }}]\n"
        'requires-python = ">=3.15"\n'
        "dependencies = []\n\n"
        "[tool.grunt]\n"
        f"title = {q(h['title'])}\n"
        f"depends_on = [{', '.join(q(d) for d in h.get('depends_on') or [])}]\n"
        f"{required}"
        f"{modules}\n"
        "# Installed into apps/grunt/.venv by `grunt app deps`: uv must not create\n"
        "# a .venv or uv.lock here (`uv run` in this folder would).\n"
        "[tool.uv]\n"
        "managed = false\n\n"
        "[tool.hatch.version]\n"
        'source = "vcs"\n\n'
        "[tool.hatch.version.raw-options]\n"
        'fallback_version = "0.0.0"\n\n'
        "# Versions are tags vX.Y.Z only, as `grunt release` reads them: other tags\n"
        "# (say agent-vX.Y.Z for a part released on its own) must not count.\n"
        "[tool.hatch.version.raw-options.scm.git]\n"
        'describe_command = ["git", "describe", "--dirty", "--tags", "--long",'
        ' "--match", "v[0-9]*"]\n\n'
        "[tool.hatch.build.targets.wheel]\n"
        f"packages = [{q(module)}]\n\n"
        "[tool.pytest.ini_options]\n"
        'asyncio_mode = "auto"\n'
        'asyncio_default_fixture_loop_scope = "session"\n'
        'asyncio_default_test_loop_scope = "session"\n'
    )


def _write_pyrightconfig(app_dir: Path, module: str) -> None:
    config = {
        "include": [module, "tests"],
        "extraPaths": [".", "../grunt"],
        "venvPath": "../grunt",
        "venv": ".venv",
        "pythonVersion": "3.15",
    }
    (app_dir / "pyrightconfig.json").write_text(json.dumps(config, indent=2) + "\n")


def _write_tests(app_dir: Path, h: dict) -> None:
    tests = app_dir / "tests"
    tests.mkdir()
    name = json.dumps(h["app_name"])
    (tests / "conftest.py").write_text(
        f'"""Test fixtures for {h["app_name"]} - built on grunt\'s shared app-test harness."""\n\n'
        "from pathlib import Path\n\n"
        "from grunt.testkit import make_app_fixtures\n\n"
        f"globals().update(make_app_fixtures(Path(__file__).parent.parent, {name}))\n",
    )


# Git


def _init_git(app_dir: Path) -> None:
    try:
        subprocess.run(["git", "init", str(app_dir)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(app_dir), "add", "."],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(app_dir), "commit", "-m", "Initial commit (grunt create-app)"],
            check=True,
            capture_output=True,
        )
        click.echo("  git: repository initialized with an initial commit.")
    except subprocess.CalledProcessError as exc:
        click.echo(f"  git: initialization failed: {exc}", err=True)
    except FileNotFoundError:
        click.echo("  git: not found, skipping.", err=True)
