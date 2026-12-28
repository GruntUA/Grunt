"""Which packages ``/api/v1/method/<path>`` may reach.

The dispatcher finds a method by importing its module, and importing runs the
module's top-level code - before anyone knows whether the caller may do
anything at all. So only the framework and the apps loaded into this process
are looked into; any other path is a 404 that imports nothing.
"""

_ROOTS: set[str] = {"grunt"}


def allow_method_roots(*packages: str) -> None:
    """Let the dispatcher look for methods in *packages* (a loaded app's)."""
    _ROOTS.update(packages)


def is_method_path(path: str) -> bool:
    """``package.module.function`` under an allowed package."""
    parts = path.split(".")
    return len(parts) > 1 and parts[0] in _ROOTS and all(p.isidentifier() for p in parts)
