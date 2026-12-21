"""Versions of the framework and apps, taken from git tags.

A release is an annotated tag ``vX.Y.Z`` (``grunt release``). Between tags the
version is the next patch as a dev release, the way hatch-vcs builds the
package metadata: ``v0.4.2`` + 3 commits -> ``0.4.3.dev3+gabc1234``, with
``.dYYYYMMDD`` added when the working tree has uncommitted changes.

A release merged into master is tagged on the merge commit there, which
develop never contains: develop counts from it all the same, as it holds the
merged side (:func:`release_tag`).

A repository without a tag counts from ``0.1``, also like hatch-vcs:
``0.1.dev12+gabc1234``. Without git (e.g. an unpacked archive) the framework
falls back to its installed package metadata and an app to ``0.0.0``.
"""

import importlib.metadata
import re
import subprocess
from datetime import date
from functools import cache
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

lazy from grunt.apps.manifest import read_manifest

FRAMEWORK_DIR = Path(__file__).resolve().parent.parent  # apps/grunt

TAG_PATTERN = "v[0-9]*"
_UNTAGGED = re.compile(r"^(?P<node>[0-9a-f]+)(?P<dirty>-dirty)?$")


def _git(repo: Path, *args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
    except OSError, subprocess.SubprocessError:
        return None


def _is_ancestor(repo: Path, commit: str, ref: str) -> bool:
    try:
        return (
            subprocess.run(
                ["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, ref],
                capture_output=True,
                timeout=5,
            ).returncode
            == 0
        )
    except OSError, subprocess.SubprocessError:
        return False


def release_tag(repo: Path, ref: str = "HEAD") -> str | None:
    """The latest ``vX.Y.Z`` tag released from ``ref``'s history, else ``None``.

    A tag on a commit of that history - or on a merge whose merged side
    (second parent) is in it: release.yml tags the merge of the release pull
    request on master, and develop, which it merged, never contains that
    merge itself. ``git describe`` sees only the former.
    """
    tags = _git(
        repo,
        "for-each-ref",
        "--sort=-v:refname",
        "--format=%(refname:short)",
        f"refs/tags/{TAG_PATTERN}",
    )
    for tag in (tags or "").splitlines():
        try:
            Version(tag[1:])
        except InvalidVersion:
            continue
        if _is_ancestor(repo, f"{tag}^{{commit}}", ref) or _is_ancestor(repo, f"{tag}^2", ref):
            return tag
    return None


def git_version(repo: Path) -> str | None:
    """Version of the checkout at ``repo`` from its latest release tag
    (:func:`release_tag`), or None without git or commits."""
    if not (repo / ".git").exists():
        return None
    # The commit and whether the tree is dirty - tags left to release_tag.
    out = _git(repo, "describe", "--always", "--dirty", "--abbrev=7", "--exclude", "*")
    m = _UNTAGGED.match(out or "")
    if not m:
        return None
    dirty = bool(m["dirty"])
    tag = release_tag(repo)
    count = _git(repo, "rev-list", "--count", f"{tag}..HEAD" if tag else "HEAD")
    if not count:
        return None
    distance = int(count)
    if tag:
        version = Version(tag[1:])
        if not distance and not dirty:
            return str(version)
        major, minor, patch = (*version.release, 0, 0)[:3]
        base = f"{major}.{minor}.{patch + 1}"
    else:
        base = "0.1"
    local = f"g{m['node']}" + (f".d{date.today():%Y%m%d}" if dirty else "")
    return f"{base}.dev{distance}+{local}"


@cache
def framework_version() -> str:
    """Version of the running framework (``grunt.__version__``)."""
    found = git_version(FRAMEWORK_DIR)
    if found:
        return found
    try:
        return importlib.metadata.version("grunt")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


@cache
def app_version(app_dir: Path) -> str:
    """Version of the app at ``apps/<name>`` from its own git tags."""
    if app_dir.resolve() == FRAMEWORK_DIR:
        return framework_version()
    return git_version(app_dir) or "0.0.0"


def required_framework(app_dir: Path) -> str:
    """The app's ``required_grunt`` specifier (``""`` = any)."""
    return str(read_manifest(app_dir)["required_grunt"])


def compatibility_error(app_dir: Path) -> str | None:
    """Why the app cannot run on this framework version, or None when it can.

    Dev releases count (``0.5.1.dev3`` satisfies ``>=0.5``); a malformed
    specifier is reported rather than silently ignored.
    """
    spec = required_framework(app_dir)
    if not spec:
        return None
    try:
        allowed = SpecifierSet(spec)
    except InvalidSpecifier:
        return f"invalid required_grunt {spec!r}"
    current = framework_version()
    if allowed.contains(current, prereleases=True):
        return None
    return f"needs grunt {spec}, running {current}"
