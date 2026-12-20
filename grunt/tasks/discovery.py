"""Finding the modules that declare a background task.

A task is known to a process only once the module defining it was imported.
The worker imports them all on start (grunt.tasks.worker); the web process
gets most of them through routes, hooks and the scheduler - and imports the
rest when it must send a task by name (grunt.tasks.retry).
"""

import importlib
import re
import sys
from pathlib import Path

from grunt.log import log
from grunt.tasks.broker import broker

_TASK_DECORATOR = re.compile(r"^@(?:retryable_task|task|broker\.task)\b", re.MULTILINE)
_SKIP_DIRS = {"tests", "__pycache__", "node_modules", "migrations"}


def _task_modules(package_dir: Path) -> list[str]:
    """Dotted names of the modules under *package_dir* that declare a task."""
    root = package_dir.parent
    found = []
    for path in sorted(package_dir.rglob("*.py")):
        rel = path.relative_to(root)
        if _SKIP_DIRS & set(rel.parts) or path.name.startswith("test_"):
            continue
        try:
            if _TASK_DECORATOR.search(path.read_text()):
                found.append(".".join(rel.with_suffix("").parts))
        except OSError, UnicodeDecodeError:
            continue
    return found


def import_task_modules(apps_dir: Path | None = None) -> list[str]:
    """Import every task-declaring module of the framework and the bench's apps."""
    packages = [Path(__file__).resolve().parents[1]]  # the grunt package
    if apps_dir is not None and apps_dir.is_dir():
        for app_dir in sorted(apps_dir.iterdir()):
            package = app_dir / app_dir.name
            if app_dir.name == "grunt" or not (package / "__init__.py").exists():
                continue
            if str(app_dir) not in sys.path:
                sys.path.insert(0, str(app_dir))
            packages.append(package)

    loaded = []
    for package in packages:
        for name in _task_modules(package):
            try:
                importlib.import_module(name)
                loaded.append(name)
            except Exception as e:  # noqa: BLE001 - one broken app must not stop the worker
                log.warning("worker.task_module_failed", module=name, error=str(e))
    log.info("worker.tasks_registered", modules=len(loaded), tasks=len(broker.get_all_tasks()))
    return loaded
