import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

import click

lazy from grunt.apps.manifest import is_app
lazy from grunt.cli.changed_tests import changed_files, select
lazy from grunt.site.manager import site_manager

# pytest-xdist; a file stays on one worker, so tests sharing state within a
# file keep their order.
PARALLEL = ["-n", "auto", "--dist", "loadfile"]
PARALLEL_FROM_FILES = 8


@click.command("test", context_settings={"ignore_unknown_options": True})
@click.argument("app", required=False)
@click.option("--doctype", help="Name of the DocType to test")
@click.option("--site", help="Site to run tests for")
@click.option(
    "--changed",
    is_flag=True,
    help="Only what the uncommitted changes can break (ruff, pytest, vitest related)",
)
@click.option(
    "--base", default="HEAD", show_default=True, help="With --changed: compare to this ref"
)
@click.argument("pytest_args", nargs=-1, type=click.UNPROCESSED)
def test(
    app: str | None = None,
    doctype: str | None = None,
    site: str | None = None,
    changed: bool = False,
    base: str = "HEAD",
    pytest_args: tuple[str, ...] = (),
):
    """Run tests for the framework, specific app, or DocType.

    The full suite runs in CI (GitHub Actions); locally use --changed.
    """

    # If app starts with '-', treat it as a pytest arg
    if app and app.startswith("-"):
        pytest_args = (app, *pytest_args)
        app = None

    if changed:
        repo = site_manager.bench_dir / "apps" / (app or "grunt")
        sys.exit(_run_changed(repo, base, pytest_args))

    apps_dir = site_manager.bench_dir / "apps"
    if app:
        if not (apps_dir / app).is_dir():
            click.echo(f"Error: App '{app}' not found at {apps_dir / app}", err=True)
            raise SystemExit(1)
        roots = [apps_dir / app]
    else:
        roots = [apps_dir / "grunt"] + sorted(
            d for d in apps_dir.iterdir() if d.is_dir() and d.name != "grunt" and is_app(d)
        )

    # One pytest session per app: each app's tests/conftest.py builds the same
    # fixtures (grunt.testkit.make_app_fixtures) and points the shared FastAPI
    # app at its own database - in one session the last conftest would win.
    runs = [(root, paths) for root in roots if (paths := _test_paths(root, doctype))]
    # An app's frontend specs (desk/, file_sources/, dashboard_widgets/) run on
    # the framework's vitest; the framework's own run in CI.
    spec_apps = [] if doctype else [r for r in roots if r.name != "grunt" and _spec_files(r)]
    if not runs and not spec_apps:
        if doctype:
            click.echo(f"No tests found for DocType '{doctype}'")
        elif app:
            click.echo(f"No tests found for app '{app}'")
        else:
            click.echo("No tests found.")
        return

    if site:
        os.environ["GRUNT_SITE"] = site

    results: list[tuple[str, int]] = []
    if runs:
        results += _run_pytest(runs, pytest_args, many=len(runs) + len(spec_apps) > 1)
    for root in spec_apps:
        click.echo(click.style(f"\n▶ {root.name}: vitest", bold=True))
        results.append((f"{root.name} (vitest)", _run_vitest(root.name, apps_dir / "grunt")))

    if len(results) > 1:
        click.echo(click.style("\nSummary", bold=True))
        for name, code in results:
            mark = click.style("✓", fg="green") if code == 0 else click.style("✗", fg="red")
            click.echo(f"  {mark} {name}")
    sys.exit(_exit_code(code for _, code in results))


def _exit_code(codes: Iterable[int]) -> int:
    """One exit status for several runs: 0 only when every run gave 0. A run
    killed by a signal has a negative returncode - ``max`` would hide it."""
    return max((abs(code) for code in codes), default=0)


def _run_pytest(
    runs: list[tuple[Path, list[Path]]], pytest_args: tuple[str, ...], many: bool
) -> list[tuple[str, int]]:
    # Run pytest via subprocess so the correct project venv is used
    venv_pytest = site_manager.bench_dir / ".venv" / "bin" / "pytest"
    pytest_bin = str(venv_pytest) if venv_pytest.exists() else shutil.which("pytest") or ""
    if not pytest_bin:
        click.echo(
            click.style("[error] pytest not found. Install it: pip install pytest", fg="red"),
            err=True,
        )
        raise SystemExit(1)

    results: list[tuple[str, int]] = []
    for root, paths in runs:
        targets = [str(p.relative_to(root)) for p in paths if p != root]
        cmd = [pytest_bin, *targets, *pytest_args]
        if "-v" not in cmd and "-q" not in cmd:
            cmd.append("-v")
        if many:
            click.echo(click.style(f"\n▶ {root.name}", bold=True))
        else:
            click.echo(f"Running tests for: {', '.join(map(str, paths))}")
        # The app's own directory anchors pytest: its conftest and pyproject.
        results.append((root.name, subprocess.run(cmd, cwd=str(root)).returncode))
    return results


# Where an app keeps the frontend pieces the framework's Vite builds; mirrors
# APP_SPEC_GLOBS in the framework's vitest.config.ts.
VITEST_MISSING = "[error] vitest not found: run npm ci in apps/grunt"
APP_FRONTEND_DIRS = ("desk", "file_sources", "dashboard_widgets", "field_appearances")


def _spec_files(root: Path) -> list[Path]:
    return sorted(
        f
        for d in APP_FRONTEND_DIRS
        if (root / d).is_dir()
        for f in (root / d).rglob("*.spec.ts")
        if not _SKIP_DIRS.intersection(f.relative_to(root).parts)
    )


def _vitest_cmd(framework: Path, *args: str) -> list[str] | None:
    """``vitest`` from the framework's node_modules (``npm ci`` in apps/grunt)."""
    local = framework / "node_modules" / ".bin" / "vitest"
    if local.exists():
        return [str(local), *args]
    if npx := shutil.which("npx"):
        return [npx, "vitest", *args]
    return None


def _run_vitest(app: str, framework: Path, *args: str) -> int:
    """The app's specs on the framework's vitest config (``GRUNT_TEST_APP``)."""
    cmd = _vitest_cmd(framework, *(args or ("run",)))
    if cmd is None:
        click.echo(click.style(VITEST_MISSING, fg="red"))
        return 1
    env = {**os.environ, "GRUNT_TEST_APP": app}
    return subprocess.run(cmd, cwd=str(framework), env=env).returncode


def _test_paths(root: Path, doctype: str | None) -> list[Path]:
    """What to run in one app (or the framework): with *doctype*, that
    DocType's tests; otherwise ``[root]`` when it has any tests at all -
    pytest then collects them itself (``testpaths``, ``norecursedirs``)."""
    if not doctype:
        has_tests = any(
            not any(part in _SKIP_DIRS for part in f.relative_to(root).parts)
            for f in root.rglob("test_*.py")
        )
        return [root] if has_tests else []
    paths: list[Path] = []
    for dt_dir in root.rglob("doctypes"):
        if not dt_dir.is_dir() or any(part in _SKIP_DIRS for part in dt_dir.parts):
            continue
        # Try both original name and snake_case/lowercase
        for cand in (doctype, doctype.lower(), doctype.replace(" ", "_").lower()):
            if (dt_dir / cand).is_dir():
                _add_tests_from_dir(dt_dir / cand, paths)
                break
    return paths


_SKIP_DIRS = {"node_modules", ".venv", "venv", "dist", ".git"}


def _add_tests_from_dir(dt_dir: Path, test_paths: list[Path]):
    """Find tests in a DocType directory."""
    # Look for tests/ folder
    if (dt_dir / "tests").is_dir():
        test_paths.append(dt_dir / "tests")

    # Look for test_*.py files in the DocType dir itself
    test_paths.extend(sorted(dt_dir.glob("test_*.py")))


def _run_changed(repo: Path, base: str, pytest_args: tuple[str, ...]) -> int:

    if not (repo / ".git").exists():
        click.echo(f"Error: {repo} is not a git repository", err=True)
        return 1
    files = changed_files(repo, base)
    if not files:
        click.echo(f"No changes against {base}.")
        return 0
    sel = select(repo, files)

    def run(title: str, cmd: list[str]) -> int:
        click.echo(click.style(f"\n▶ {title}", bold=True))
        return subprocess.run(cmd, cwd=str(repo)).returncode

    def rel(paths) -> list[str]:
        return sorted(str(p.relative_to(repo)) for p in paths)

    codes: list[int] = []
    if sel.python:
        codes.append(run("ruff", [sys.executable, "-m", "ruff", "check", *rel(sel.python)]))
    pytest = [sys.executable, "-m", "pytest", "-q"]
    if sel.full:
        codes.append(run(f"pytest: all ({sel.full} changed)", [*pytest, *PARALLEL, *pytest_args]))
    elif sel.tests:
        tests = rel(sel.tests)
        # Starting workers costs a few seconds - only worth it for a bigger batch.
        parallel = PARALLEL if len(tests) >= PARALLEL_FROM_FILES else []
        codes.append(run(f"pytest: {len(tests)} files", [*pytest, *parallel, *tests, *pytest_args]))
    if sel.frontend:
        related = ("related", "--run", "--passWithNoTests", *rel(sel.frontend))
        click.echo(click.style("\n▶ vitest related", bold=True))
        if repo.name == "grunt":
            if cmd := _vitest_cmd(repo, *related):
                codes.append(subprocess.run(cmd, cwd=str(repo)).returncode)
            else:
                click.echo(click.style(VITEST_MISSING, fg="red"))
                codes.append(1)
        else:
            # vitest runs from the framework: paths relative to the app don't resolve there.
            files = (str(p) for p in sorted(sel.frontend))
            framework = site_manager.bench_dir / "apps" / "grunt"
            codes.append(_run_vitest(repo.name, framework, *related[:3], *files))

    if sel.uncovered and not sel.full:
        click.echo(click.style("\nNo tests name these changes (CI runs everything):", fg="yellow"))
        for name in rel(sel.uncovered):
            click.echo(f"  {name}")
    return _exit_code(codes)
