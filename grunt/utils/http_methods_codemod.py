"""Codemod: every ``@whitelist`` declares its HTTP method.

* ``@whitelist()`` / ``@grunt.whitelist`` / ``@whitelist(perm=...)`` without
  ``method=`` get ``method="POST"`` - the safe default (POST changes things);
  the methods that only read are switched to GET by hand afterwards, with
  :func:`candidates` listing the likely ones.
* a positional ``@whitelist(True)`` becomes ``allow_guest=True`` (keyword-only now).
* client scripts: ``grunt.call({ method: 'x', args: A })`` -> ``grunt.call('x', A)``
  - only the positional form is left.

Run it through ``grunt codemod http-methods``; then ``ruff format``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from grunt.apps import deps

_SKIP_DIRS = {"node_modules", ".venv", "dist", "uploads", "__pycache__", "migrations", "tests"}

# What a method that only reads must not call (a rough filter - a person decides).
_WRITES = re.compile(
    r"\.save\(|\.insert\(|\.delete\(|delete_doc|db\.set|\.set_value\(|enqueue|\.kiq\(|"
    r"send|commit\(|\.submit\(|\.cancel\(|rename|\.write_|\.unlink\(|bulk_"
)
_READ_NAMES = ("get_", "list_", "search_", "count_", "fetch_", "load_", "read_")


def _is_whitelist(node: ast.expr) -> bool:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr == "whitelist"
    return isinstance(target, ast.Name) and target.id == "whitelist"


def _declares_method(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and any(k.arg == "method" for k in node.keywords)


def _decorators(tree: ast.AST) -> list[ast.expr]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found.extend(d for d in node.decorator_list if _is_whitelist(d))
    return found


def _end(node: ast.expr) -> tuple[int, int]:
    """0-based line and byte column where *node* ends."""
    assert node.end_lineno is not None and node.end_col_offset is not None
    return node.end_lineno - 1, node.end_col_offset


def _default_method(dec: ast.Call) -> bytes:
    """``method="POST"``, or GET for ``session_cookie=True`` (allowed on GET only)."""
    cookie = any(
        k.arg == "session_cookie" and isinstance(k.value, ast.Constant) and k.value.value is True
        for k in dec.keywords
    )
    return b'method="GET"' if cookie else b'method="POST"'


def rewrite_python(source: str) -> str:
    """*source* with ``method="POST"`` on every ``@whitelist`` that lacks ``method=``."""
    tree = ast.parse(source)
    lines = [line.encode() for line in source.splitlines(keepends=True)]
    # (line index, byte column, old byte length, new bytes) - applied back to front
    edits: list[tuple[int, int, int, bytes]] = []
    for dec in _decorators(tree):
        if _declares_method(dec):
            continue
        if not isinstance(dec, ast.Call):
            end_line, end_col = _end(dec)
            edits.append((end_line, end_col, 0, b'(method="POST")'))
            continue
        if dec.args:  # whitelist(allow_guest) - its only positional
            arg = dec.args[0]
            edits.append(
                (arg.lineno - 1, arg.col_offset, 0, _default_method(dec) + b", allow_guest=")
            )
            continue
        line, col = _end(dec.func)
        # the "(" right after the callee
        while lines[line][col : col + 1] != b"(":
            col += 1
            if col >= len(lines[line]):
                line, col = line + 1, 0
        sep = b", " if dec.keywords else b""
        edits.append((line, col + 1, 0, _default_method(dec) + sep))
    for line, col, length, new in sorted(edits, reverse=True):
        lines[line] = lines[line][:col] + new + lines[line][col + length :]
    return b"".join(lines).decode()


_CALL = re.compile(r"grunt\.call\(\s*\{")


def _matching(text: str, start: int, open_: str, close: str) -> int | None:
    """Index of the bracket closing the one at *start* (strings skipped)."""
    depth, i, quote = 0, start, None
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == open_:
            depth += 1
        elif ch == close:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _split_top(text: str) -> list[str]:
    """*text* split on commas outside brackets and strings."""
    parts, depth, quote, cur = [], 0, None, ""
    i = 0
    while i < len(text):
        ch = text[i]
        cur += ch
        if quote:
            if ch == "\\" and i + 1 < len(text):
                cur += text[i + 1]
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(cur[:-1])
            cur = ""
        i += 1
    parts.append(cur)
    return [p.strip() for p in parts if p.strip()]


_PROP = re.compile(r"^(method|args)\s*:\s*(.+)$", re.S)


def rewrite_js(source: str) -> str:
    """*source* with object-form ``grunt.call({...})`` turned positional."""
    out, pos = [], 0
    for m in _CALL.finditer(source):
        if m.start() < pos:
            continue
        brace = m.end() - 1
        end = _matching(source, brace, "{", "}")
        if end is None:
            continue
        close = end + 1
        while close < len(source) and source[close].isspace():
            close += 1
        if close >= len(source) or source[close] != ")":
            continue
        props: dict[str, str] = {}
        for part in _split_top(source[brace + 1 : end]):
            if part in ("method", "args"):  # shorthand `{ method, args }`
                props[part] = part
                continue
            pm = _PROP.match(part)
            if pm is None:
                props = {}
                break
            props[pm.group(1)] = pm.group(2).strip()
        if "method" not in props:
            continue
        args = f"{props['method']}, {props['args']}" if "args" in props else props["method"]
        out.append(source[pos : m.start()])
        out.append(f"grunt.call({args})")
        pos = close + 1
    out.append(source[pos:])
    return "".join(out)


def package_name(app_dir: Path) -> str:
    """The app's Python package - from its ``pyproject.toml`` (a worktree's
    directory is named otherwise)."""
    return (deps.package_name(app_dir) or app_dir.name).replace("-", "_")


def _modules(app_dir: Path) -> list[tuple[str, Path]]:
    package = app_dir / package_name(app_dir)
    found = []
    for file in sorted(package.rglob("*.py")):
        rel = file.relative_to(app_dir)
        if _SKIP_DIRS & set(rel.parts):
            continue
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if all(p.isidentifier() for p in parts):
            found.append((".".join(parts), file))
    return found


def python_files(app_dir: Path) -> list[Path]:
    """The app's Python modules a rewrite looks at."""
    return [f for _, f in _modules(app_dir)]


def js_files(app_dir: Path) -> list[Path]:
    """The app's client scripts and desk code (``*.js``/``*.ts``/``*.vue``)."""
    found = []
    for ext in ("*.js", "*.ts", "*.vue"):
        for file in app_dir.rglob(ext):
            rel = file.relative_to(app_dir)
            if _SKIP_DIRS & set(rel.parts) or file.name.endswith(".d.ts"):
                continue
            found.append(file)
    return sorted(found)


def candidates(app_dir: Path) -> list[str]:
    """Whitelisted POST methods of *app_dir* that look like they only read."""
    out = []
    for module, file in _modules(app_dir):
        source = file.read_text(encoding="utf-8")
        if "whitelist" not in source:
            continue
        tree = ast.parse(source)
        for node, prefix in _functions(tree, module):
            decs = [d for d in node.decorator_list if _is_whitelist(d)]
            if not decs or _declares_method(decs[0]) and not _is_post(decs[0]):
                continue
            if not node.name.startswith(_READ_NAMES):
                continue
            body = ast.get_source_segment(source, node) or ""
            if _WRITES.search(body):
                continue
            out.append(f"{prefix}.{node.name}")
    return out


def _is_post(dec: ast.expr) -> bool:
    if not isinstance(dec, ast.Call):
        return True
    for k in dec.keywords:
        if k.arg == "method":
            return isinstance(k.value, ast.Constant) and k.value.value == "POST"
    return True


def _functions(tree: ast.Module, module: str):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node, module
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    yield item, f"{module}.{node.name}"
