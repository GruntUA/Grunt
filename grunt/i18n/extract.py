"""Source-string extractor.

Walks the bench for translatable strings and returns them as a flat list of
``{source, context, kind, origin, plural_source, occurrences}`` dicts:

* Python - ``_("...")``, ``pgettext("ctx", "...")``, ``ngettext("s", "p", n)``
* Vue/TS - ``t('...')`` / ``$t("...")`` / ``tn('s', 'p', n)``; client scripts - ``__('...')``
  (``"ctx|msg"`` splits into context)
* DocType JSON - ``label`` / ``description`` / ``placeholder`` / Select ``options``
  / status indicators, keyed by the ``meta:`` / ``help:`` / ``hint:`` / ``select:``
  / ``status:`` msgctxt convention
* standard records (``records/``) - values of ``translatable`` text fields
  (``record:<DocType>.<field>``)

Consumed by ``grunt i18n extract`` (regenerates PO/POT) and by the Translate
app's registry view. Results are cached in-process (see :func:`get_sources`).
"""

import ast
import json
import re
import time
from pathlib import Path
from typing import Any, TypeGuard

from grunt.i18n.meta import SELECT_FIELDTYPES, option_values
lazy from grunt.site.manager import site_manager

_PY_FUNCS = {"_", "gettext", "pgettext", "ngettext", "N_", "NP_"}
# Registration calls whose keyword strings are shown in the UI and translated
# where they are served (e.g. ``@doc_action(label=..., confirm=...)``).
_PY_LABEL_CALLS = {"doc_action": ("label", "confirm"), "register_doc_action": ("label", "confirm")}
# t('…') / $t('…') in Vue/TS, __('…') in client scripts (DocType .js files),
# N_('…') - a marked-only key (module constants translated where rendered).
_TS_CALL = re.compile(r"(?<![\w$])(?:\$?t|__|N_)\(\s*(['\"])(.+?)\1")
# tn('1 apple', '{n} apples', n) - the frontend plural helper.
_TS_PLURAL = re.compile(r"(?<![\w$])tn\(\s*(['\"])(.+?)\1\s*,\s*(['\"])(.+?)\3")
# {{ _("…") }} / pgettext("ctx", "…") / ngettext("s", "p", n) in Jinja templates.
_JINJA_CALL = re.compile(
    r"(?<![\w.])(_|pgettext|ngettext)\(\s*(['\"])(.+?)\2(?:\s*,\s*(['\"])(.+?)\4)?"
)
_JINJA_SUFFIXES = (".html", ".j2", ".jinja")
# "10", "1.5", "30d", "365d", "50%" - codes / magnitudes, nothing to translate.
_NUMERIC_TOKEN = re.compile(r"^\d+(?:[.,]\d+)?[a-z%]{0,3}$")
_SKIP_DIRS = {
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".git",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "tests",
    "test",
}

# in-process cache
# (when it was filled, the rows)
_cache: tuple[float, list[dict[str, Any]]] | None = None
_CACHE_TTL = 120.0


def get_sources(*, force: bool = False) -> list[dict[str, Any]]:
    """Cached :func:`extract_all` (TTL 120s)."""
    global _cache
    if not force and _cache is not None and (time.monotonic() - _cache[0]) < _CACHE_TTL:
        return _cache[1]
    rows = extract_all()
    _cache = (time.monotonic(), rows)  # the TTL starts once the scan is done
    return _cache[1]


def invalidate() -> None:
    global _cache
    _cache = None


def set_cache(rows: list[dict[str, Any]]) -> None:
    """Prime the cache with an already-computed result (used by the scan task)."""
    global _cache
    _cache = (time.monotonic(), rows)


# walker
def extract_all(
    bench_dir: Path | None = None, origins: set[str] | None = None
) -> list[dict[str, Any]]:
    """Scan every app under ``<bench>/apps`` (or just those in *origins*)."""
    if bench_dir is None:
        bench_dir = site_manager.bench_dir
    apps_dir = Path(bench_dir) / "apps"

    found: dict[tuple[str, str], dict[str, Any]] = {}

    def add(
        source: str,
        context: str,
        kind: str,
        origin: str,
        where: str,
        plural_source: str = "",
    ) -> None:
        source = (source or "").strip()
        # Explicit calls in code are always kept ("30s" in t('30s') is a label);
        # the number filter guards against junk from scanned metadata.
        if not source or (kind != "code" and not _worth_translating(source)):
            return
        key = (source, context)
        row = found.get(key)
        if row is None:
            found[key] = {
                "source": source,
                "context": context,
                "kind": kind,
                "origin": origin,
                "plural_source": plural_source,
                "occurrences": [where],
            }
        else:
            if plural_source and not row.get("plural_source"):
                row["plural_source"] = plural_source
            if where not in row["occurrences"]:
                row["occurrences"].append(where)

    records: list[tuple[str, str, str]] = []
    for app_dir in sorted(p for p in apps_dir.iterdir() if p.is_dir()):
        origin = "grunt" if app_dir.name == "grunt" else app_dir.name
        if origins is not None and origin not in origins:
            continue
        for path in _iter_files(app_dir):
            rel = str(path.relative_to(apps_dir))
            suffix = path.suffix.lower()
            try:
                text = path.read_text()
            except OSError, UnicodeDecodeError:
                continue
            if suffix == ".py":
                _scan_python(text, rel, origin, add)
            elif suffix in (".vue", ".ts", ".js", ".tsx"):
                _scan_ts(text, rel, origin, add)
            elif suffix in _JINJA_SUFFIXES:
                _scan_jinja(text, rel, origin, add)
            elif path.name == "manifest.json" and path.parent.parent.name == "field_appearances":
                _scan_appearance_manifest(text, rel, origin, add)
            elif suffix == ".json" and f"{path.parent.name}.json" == path.name:
                if "records" in path.parts:
                    records.append((text, rel, origin))
                else:
                    _scan_doctype_json(text, rel, origin, add)

    if records:
        translatable = _translatable_fields(apps_dir)
        for text, rel, origin in records:
            _scan_record_json(text, rel, origin, add, translatable)

    return [{**row, "occurrences": ", ".join(row["occurrences"][:20])} for row in found.values()]


def _iter_files(root: Path):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        yield path


def _worth_translating(s: str) -> bool:
    """Filter out numbers / codes: ``10``, ``1.5``, ``30d``, ``50%``, ``-``.

    A string with no letter at all, or a bare magnitude with a tiny unit
    suffix, is never a UI label.
    """
    if not any(ch.isalpha() for ch in s):
        return False
    return not _NUMERIC_TOKEN.match(s)


def _split_ctx(raw: str) -> tuple[str, str]:
    return tuple(raw.split("|", 1)) if "|" in raw else ("", raw)  # type: ignore[return-value]


def _scan_python(text: str, rel: str, origin: str, add) -> None:
    if (
        "gettext" not in text
        and "_(" not in text
        and '"fieldname"' not in text
        and not any(f"{fn}(" in text for fn in _PY_LABEL_CALLS)
    ):
        return
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            _scan_field_dict(node, rel, origin, add)
            continue
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name):
            name = fn.id
        elif isinstance(fn, ast.Attribute):
            name = fn.attr
        else:
            name = ""
        if name in _PY_LABEL_CALLS:
            for kw in node.keywords:
                if kw.arg in _PY_LABEL_CALLS[name] and _is_str(kw.value) and kw.value.value:
                    add(kw.value.value, "", "code", origin, f"{rel}:{node.lineno}")
            continue
        if name not in _PY_FUNCS or not node.args:
            continue
        where = f"{rel}:{node.lineno}"
        if name in ("pgettext", "NP_") and len(node.args) >= 2:
            ctx, msg = node.args[0], node.args[1]
            if _is_str(ctx) and _is_str(msg):
                add(msg.value, ctx.value, "code", origin, where)
        elif name == "ngettext" and len(node.args) >= 2:
            sing, plur = node.args[0], node.args[1]
            if _is_str(sing) and _is_str(plur):
                add(sing.value, "", "code", origin, where, plural_source=plur.value)
        elif _is_str(node.args[0]):
            add(node.args[0].value, "", "code", origin, where)


def _scan_field_dict(node: ast.Dict, rel: str, origin: str, add) -> None:
    """A DocField-shaped literal (``{"fieldname": ..., "label": "..."}``) built in
    code - e.g. dynamic schemas, dialog fields - is served with ``_(label)``."""
    keys = {
        k.value: v
        for k, v in zip(node.keys, node.values, strict=True)
        if k is not None and _is_str(k)
    }
    label = keys.get("label")
    if "fieldname" in keys and label is not None and _is_str(label) and label.value:
        add(label.value, "", "code", origin, f"{rel}:{node.lineno}")


def _is_str(node: ast.expr | None) -> TypeGuard[ast.Constant]:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _scan_ts(text: str, rel: str, origin: str, add) -> None:
    for m in _TS_PLURAL.finditer(text):
        line = text.count("\n", 0, m.start()) + 1
        add(m.group(2), "", "code", origin, f"{rel}:{line}", plural_source=m.group(4))
    for m in _TS_CALL.finditer(text):
        context, source = _split_ctx(m.group(2))
        line = text.count("\n", 0, m.start()) + 1
        add(source, context, "code", origin, f"{rel}:{line}")


def _scan_jinja(text: str, rel: str, origin: str, add) -> None:
    if "_(" not in text and "gettext(" not in text:
        return
    for m in _JINJA_CALL.finditer(text):
        fn, first, second = m.group(1), m.group(3), m.group(5)
        where = f"{rel}:{text.count(chr(10), 0, m.start()) + 1}"
        if fn == "pgettext" and second is not None:
            add(second, first, "code", origin, where)
        elif fn == "ngettext" and second is not None:
            add(first, "", "code", origin, where, plural_source=second)
        elif fn == "_":
            add(first, "", "code", origin, where)


def _translatable_fields(apps_dir: Path) -> dict[str, set[str]]:
    """``{DocType: {fieldname}}`` of the ``translatable`` text fields in every app."""
    out: dict[str, set[str]] = {}
    for path in apps_dir.glob("*/**/doctypes/*/*.json"):
        if path.stem != path.parent.name or any(p in _SKIP_DIRS for p in path.parts):
            continue
        try:
            dt = json.loads(path.read_text())
        except OSError, ValueError:
            continue
        if not isinstance(dt, dict) or not dt.get("name"):
            continue
        out[dt["name"]] = {
            f["fieldname"]
            for f in dt.get("fields") or []
            if f.get("translatable") and f.get("fieldtype") not in SELECT_FIELDTYPES
        }
    return out


def _scan_record_json(
    text: str, rel: str, origin: str, add, translatable: dict[str, set[str]]
) -> None:
    """Values of ``translatable`` text fields in a standard record (child rows too)."""
    try:
        record = json.loads(text)
    except json.JSONDecodeError:
        return

    def walk(doc: dict[str, Any]) -> None:
        doctype = doc.get("doctype") or ""
        fields = translatable.get(doctype, set())
        for key, value in doc.items():
            if key in fields and isinstance(value, str):
                add(value, f"record:{doctype}.{key}", "meta", origin, rel)
            elif isinstance(value, str):
                # A Jinja template stored in a record (a notification's text).
                _scan_jinja(value, rel, origin, add)
            elif isinstance(value, list):
                for row in value:
                    if isinstance(row, dict):
                        walk(row)

    if isinstance(record, dict):
        walk(record)


def _scan_appearance_manifest(text: str, rel: str, origin: str, add) -> None:
    """The name of a field appearance, listed in the DocType designer."""
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError:
        return
    if isinstance(manifest, dict) and isinstance(manifest.get("label"), str):
        add(manifest["label"], "", "meta", origin, rel)


def _scan_doctype_json(text: str, rel: str, origin: str, add) -> None:
    try:
        dt = json.loads(text)
    except json.JSONDecodeError:
        return
    if not isinstance(dt, dict) or "fields" not in dt:
        return
    name = dt.get("name")
    if not name:
        return
    if dt.get("label"):
        add(dt["label"], f"meta:{name}", "meta", origin, rel)
    if dt.get("description"):
        add(dt["description"], f"help:{name}", "meta", origin, rel)
    # label / description / placeholder each get a distinct context so they never
    # collapse into one registry row (mirrors grunt.i18n.meta.translate_doctype_meta).
    _attr_ctx = {"label": "meta", "description": "help", "placeholder": "hint"}
    for field in dt.get("fields") or []:
        fn = field.get("fieldname") or ""
        for attr, prefix in _attr_ctx.items():
            if field.get(attr):
                add(field[attr], f"{prefix}:{name}.{fn}", "meta", origin, rel)
        if field.get("translatable") and field.get("fieldtype") in SELECT_FIELDTYPES:
            for opt in option_values(field.get("options")):
                add(opt, f"select:{name}.{fn}", "meta", origin, rel)
    for ind in dt.get("status_indicators") or []:
        if ind.get("label"):
            add(ind["label"], f"status:{name}", "meta", origin, rel)
