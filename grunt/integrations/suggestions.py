"""Integrations hand over values; the core writes what they may write and turns
the rest into ``ChangeSuggestion`` records a person accepts or rejects.

How each field is treated is the app's declaration (:mod:`.field_sources`):

* ``own`` - written when it differs;
* ``fill`` - written while the document's field is empty; once a person has
  filled it, a different value is an ``Update`` suggestion;
* ``suggest`` - an ``Update`` suggestion while it differs; once the document
  matches, the open suggestion is ``Outdated``.

Fields listed together in ``groups`` make one suggestion, accepted or rejected
as a whole (a status and its date). ``None`` is a value the source doesn't know:
it never makes a difference by itself (a person fills it when accepting).
A rejected suggestion stays silent while
neither the document's nor the source's value changes.

Writes run through the ordinary save (validation, controllers, versions) with
the source recorded on the version. A document that fails validation for any
reason is skipped and gets a ``Note`` with the error; the sync goes on.

Call these in a system context (a scheduled sync); a person acts on the
suggestions through the whitelisted :func:`list_for`, :func:`accept`,
:func:`reject` and :func:`mark_created` - rights are those on the document,
not on ``ChangeSuggestion`` (its rows are written past its own permissions).
"""

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from grunt.api.context import whitelist
from grunt.config import settings
from grunt.db.api import GruntDB
from grunt.errors import forbidden
from grunt.i18n import _
from grunt.integrations.field_sources import field_mode, has_sources
from grunt.local import require_session, user_id, with_change_source
from grunt.log import log
lazy from grunt.document.api import documents
lazy from grunt.document.collection import error_text
lazy from grunt.metadata.registry import doctype_registry
lazy from grunt.permissions.guards import doc_guard, read_guard
lazy from grunt.permissions.rbac import permission_checker

DOCTYPE = "ChangeSuggestion"
OPEN, ACCEPTED, REJECTED, OUTDATED = "Open", "Accepted", "Rejected", "Outdated"

_db = GruntDB()  # stateless: reads through the context's session


@dataclass
class SyncResult:
    written: list[str] = field(default_factory=list)
    # Fields with an open suggestion after the call; ``new`` - those whose
    # suggestion this call opened (first time, or the proposal changed).
    suggested: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    closed: int = 0
    error: str | None = None


@dataclass(frozen=True)
class Suggested:
    """The open suggestion a call left: *new* - this call opened it (first time,
    or the proposal changed); otherwise it was already open as it is."""

    name: str
    new: bool


def plain(value: Any) -> Any:
    """A value as stored in a suggestion and compared: JSON-safe, empty = None."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _number(value: Any) -> float | None:
    if _is_number(value):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _moment(value: Any) -> datetime | None:
    """A date / datetime string as an aware datetime (naive - UTC)."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _moment_of(value: Any) -> datetime:
    """A stored timestamp (datetime or ISO text) as an aware datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    moment = _moment(str(value))
    if moment is None:
        raise ValueError(f"not a timestamp: {value!r}")
    return moment


def _same(a: Any, b: Any) -> bool:
    """Equal as a person reads them: "5" is 5, a date is its midnight, naive is UTC.
    Two texts compare as texts ("0012" is not "12")."""
    a, b = plain(a), plain(b)
    if a == b:
        return True
    if (
        (_is_number(a) or _is_number(b))
        and (x := _number(a)) is not None
        and (y := _number(b)) is not None
    ):
        return x == y
    if (x := _moment(a)) is not None and (y := _moment(b)) is not None:
        return x == y
    return False


def _same_map(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    a, b = a or {}, b or {}
    return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)


def _now() -> datetime:
    return datetime.now(UTC)


async def _rows(**filters: Any) -> list[Any]:
    return await _db.get_all(
        DOCTYPE,
        filters=filters,
        fields=["*"],
        order_by="created_at",
        order="desc",
        limit=None,
    )


async def _write(name: str | None, values: dict[str, Any]) -> str:
    """Create (*name* None) or update a suggestion - past its own permissions."""
    if name is None:
        doc = await documents.new_doc(DOCTYPE, values, ignore_permissions=True)
        return str(doc["name"])
    await documents.save_doc(DOCTYPE, name, values, ignore_permissions=True)
    return name


async def _set_status(name: str, status: str, by: str | None = None) -> None:
    await _write(name, {"status": status, "resolved_at": _now(), "resolved_by": by})


async def _outdate(row: Any) -> None:
    """The suggestion no longer applies; a rejection keeps who rejected it and when."""
    if row.status == REJECTED:
        await _write(str(row.name), {"status": OUTDATED})
    else:
        await _set_status(str(row.name), OUTDATED)


async def _upsert(
    key: dict[str, Any],
    *,
    current: dict[str, Any] | None,
    proposed: dict[str, Any] | None,
    note: str | None,
    source_key: str | None,
) -> Suggested | None:
    """Open (or refresh) the suggestion with *key*; ``None`` - the latest one is
    a rejection of these very values, which keeps it silent.

    A changed proposal (or note) is a new suggestion: the open one is outdated,
    so a person never accepts a value they haven't seen."""
    rows = await _rows(**key, status__in=[OPEN, REJECTED])  # newest first

    def proposes(r: Any) -> bool:
        return _same_map(r.proposed_value, proposed) and (r.note or None) == (note or None)

    latest = rows[0] if rows else None
    if (
        latest is not None
        and latest.status == REJECTED
        and proposes(latest)
        and _same_map(latest.current_value, current)
    ):
        return None
    values = {
        "current_value": current,
        "proposed_value": proposed,
        "note": note,
        "source_key": source_key,
    }
    if opened := next((r for r in rows if r.status == OPEN), None):
        if proposes(opened):
            if not (
                _same_map(opened.current_value, current)
                and (opened.source_key or None) == (source_key or None)
            ):
                await _write(str(opened.name), values)
            return Suggested(str(opened.name), new=False)
        await _outdate(opened)
    return Suggested(await _write(None, {**key, **values, "status": OPEN}), new=True)


async def _close_other_groups(
    source: str, doctype: str, name: str, members: tuple[str, ...]
) -> int:
    """Open updates of these fields grouped differently (``groups`` changed): outdated."""
    rows = await _rows(
        source=source, ref_doctype=doctype, ref_name=name, kind="Update", status=OPEN
    )
    closed = 0
    for r in rows:
        fields = set((r.fields or "").split(","))
        if fields != set(members) and fields & set(members):
            await _outdate(r)
            closed += 1
    return closed


async def _close(key: dict[str, Any]) -> int:
    """Outdate the open and rejected suggestions with *key* (the difference is gone)."""
    rows = await _rows(**key, status__in=[OPEN, REJECTED])
    for r in rows:
        await _outdate(r)
    return len(rows)


def _check_mode(doctype: str, fieldname: str, source: str) -> str | None:
    mode = field_mode(doctype, fieldname, source)
    if mode is None:
        message = f"{source} may not write {doctype}.{fieldname} (not in its field_sources)"
        if settings.debug:
            raise ValueError(message)
        log.warning("suggestions.undeclared_field", doctype=doctype, field=fieldname, source=source)
    return mode


async def sync_values(
    doctype: str,
    name: str,
    values: Mapping[str, Any],
    *,
    source: str,
    source_key: str | None = None,
    notes: Mapping[str, str] | None = None,
    groups: Sequence[Sequence[str]] = (),
) -> SyncResult:
    """Bring *values* from *source* into the document - see the module docstring."""
    result = SyncResult()
    doc = await documents.get_doc(doctype, name)
    notes = notes or {}

    writes: dict[str, Any] = {}
    suggest: dict[str, Any] = {}
    for fieldname, value in values.items():
        mode = _check_mode(doctype, fieldname, source)
        current = doc.get(fieldname)
        if plain(value) is None and mode == "own":
            continue  # a value the source doesn't know never clears the field
        if mode == "own" and not _same(current, value):
            writes[fieldname] = value
        elif mode == "fill" and plain(current) is None:
            if plain(value) is not None:
                writes[fieldname] = value
        elif mode in ("fill", "suggest"):
            # Filled by a person (fill) or the source only proposes (suggest).
            suggest[fieldname] = value

    group_of: dict[str, tuple[str, ...]] = {}
    for group in groups:
        members = tuple(sorted(f for f in group if f in suggest))
        for f in members:
            group_of[f] = members
    seen: set[tuple[str, ...]] = set()
    for fieldname in suggest:
        members = group_of.get(fieldname, (fieldname,))
        if members in seen:
            continue
        seen.add(members)
        key = {
            "source": source,
            "ref_doctype": doctype,
            "ref_name": name,
            "kind": "Update",
            "fields": ",".join(members),
        }
        current = {f: plain(doc.get(f)) for f in members}
        proposed = {f: plain(suggest[f]) for f in members}
        # None - a value the source doesn't know: never a difference by itself.
        known = {f: v for f, v in proposed.items() if v is not None}
        result.closed += await _close_other_groups(source, doctype, name, members)
        if all(_same(current[f], v) for f, v in known.items()):
            result.closed += await _close(key)
            continue
        note = "\n".join(notes[f] for f in members if notes.get(f)) or None
        opened = await _upsert(
            key, current=current, proposed=proposed, note=note, source_key=source_key
        )
        if opened:
            result.suggested.extend(members)
            if opened.new:
                result.new.extend(members)

    error_key = {
        "source": source,
        "ref_doctype": doctype,
        "ref_name": name,
        "kind": "Note",
        "source_key": f"{source_key or name}:error",
    }
    if not writes:
        # Nothing left to write (a person fixed the document): no failure to report.
        await _close(error_key)
    else:
        session = require_session()
        try:
            async with session.begin_nested():
                with with_change_source(source):
                    # Based on the copy read above: a person's save meanwhile wins.
                    base = {"__base_modified_at": doc.get("modified_at")}
                    await documents.save_doc(doctype, name, {**writes, **base})
        except Exception as e:  # noqa: BLE001 - one broken document must not stop the sync
            result.error = error_text(e)
            log.warning("suggestions.write_failed", doctype=doctype, name=name, error=result.error)
            await suggest_note(
                doctype,
                name,
                source=source,
                source_key=f"{source_key or name}:error",
                note=_("Could not save the data from the source: %(error)s")
                % {"error": result.error},
            )
        else:
            result.written = list(writes)
            await _close(error_key)
    return result


async def suggest_create(
    doctype: str,
    values: Mapping[str, Any],
    *,
    source: str,
    source_key: str,
    note: str | None = None,
) -> Suggested | None:
    """Suggest creating a *doctype* document with *values* (prefilled in its form)."""
    key = {"source": source, "ref_doctype": doctype, "kind": "Create", "source_key": source_key}
    proposed = {k: plain(v) for k, v in values.items()}
    return await _upsert(key, current=None, proposed=proposed, note=note, source_key=source_key)


async def suggest_note(
    doctype: str,
    name: str | None,
    *,
    source: str,
    source_key: str,
    note: str,
) -> Suggested | None:
    """A note for a person on a document (or on *doctype* as a whole, *name* None).

    A note on a document shows in its form, which offers suggestions only for a
    DocType the app declares in ``field_sources`` (``{"Department": {}}`` is
    enough) - a note on another DocType's document is refused."""
    if name and not has_sources(doctype):
        raise ValueError(
            f"{source}: a note on a {doctype} document would never show - "
            f"declare {doctype} in the app's field_sources"
        )
    key = {"source": source, "ref_doctype": doctype, "kind": "Note", "source_key": source_key}
    if name:
        key["ref_name"] = name
    return await _upsert(key, current=None, proposed=None, note=note, source_key=source_key)


async def sweep_suggestions(source: str, seen_keys: Collection[str]) -> int:
    """After a full sync: outdate *source*'s open and rejected suggestions whose
    key (``source_key``, else the document) was not seen this time."""
    seen = set(seen_keys)
    closed = 0
    for r in await _rows(source=source, status__in=[OPEN, REJECTED]):
        key = r.source_key or r.ref_name
        if key and key.split(":error")[0] in seen:
            continue
        await _outdate(r)
        closed += 1
    return closed


# Reading: the target's hidden fields ----------------------------------------

_VALUES = ("current_value", "proposed_value")


def _as_map(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


async def _hidden_on(doctype: str | None, user: str, cache: dict[str, frozenset[str] | None]):
    """Fields of *doctype* hidden from *user* (``None`` - the DocType is gone)."""
    if not doctype:
        return None
    if doctype not in cache:
        meta = await doctype_registry.get_meta(doctype)
        cache[doctype] = (
            None if meta is None else await permission_checker.hidden_fields(meta, user=user)
        )
    return cache[doctype]


def _blank(row: dict[str, Any]) -> None:
    for k in (*_VALUES, "note"):
        if k in row:
            row[k] = None


async def _hide_in(row: dict[str, Any], user: str, cache: dict) -> None:
    if not any(k in row for k in (*_VALUES, "note")):
        return
    known = {k: row.get(k) for k in ("ref_doctype", "fields", "proposed_value") if k in row}
    # A create suggestion's fields are its proposed keys - a note there needs them.
    needed = ["ref_doctype", "fields", *(["proposed_value"] if "note" in row else [])]
    missing = [k for k in needed if k not in known]
    if missing:
        # A list asked for values but not for what they are about: look it up.
        stored = (
            await _db.get_value(DOCTYPE, row["name"], missing, as_dict=True)
            if row.get("name")
            else None
        )
        if not stored:
            _blank(row)
            return
        known.update({k: stored.get(k) for k in missing})
    hidden = await _hidden_on(known.get("ref_doctype"), user, cache)
    if not hidden:
        return
    fields = [f for f in (known.get("fields") or "").split(",") if f]
    if any(f in hidden for f in fields):
        # A change to a field the reader may not see: not even what it is.
        _blank(row)
        return
    if not fields and "note" in row:
        # A create suggestion: its note may tell a hidden proposed value.
        proposed = _as_map(known.get("proposed_value"))
        if isinstance(proposed, dict) and any(f in hidden for f in proposed):
            row["note"] = None
    for k in _VALUES:
        value = _as_map(row.get(k))
        if isinstance(value, dict):
            row[k] = {f: v for f, v in value.items() if f not in hidden}


async def hide_target_fields(**kwargs: Any) -> None:
    """``after_read`` of ``ChangeSuggestion``: values of fields the reader may not
    see on the target DocType never leave the server. A change to such a field
    is not even readable through its document (``access_from_fields``); one the
    reader's own rules show (``access_from_roles``) is read without its values,
    a create suggestion without those fields. (No query can probe them either:
    they are the DocType's ``masked_fields``.)

    Fails closed: should a lookup fail, the rows are blanked (values and notes)
    and the error is raised - a read hook's error fails the read."""
    if kwargs.get("method") == "aggregate":
        return  # masked fields can't be grouped or aggregated by
    user = kwargs.get("user") or ""
    data = kwargs.get("data")
    rows = [
        r
        for r in (kwargs.get("doc"), *(data if isinstance(data, list) else [data]))
        if isinstance(r, dict)
    ]
    try:
        cache: dict[str, frozenset[str] | None] = {}
        for row in rows:
            await _hide_in(row, user, cache)
    except Exception:
        for row in rows:
            _blank(row)
        raise


# A person acts on suggestions ------------------------------------------------


async def _may(doctype: str, action: str, name: str | None = None) -> bool:
    try:
        if name:
            await doc_guard(doctype, name, action)  # type: ignore[arg-type]
            return True
        meta = await doctype_registry.get_meta(doctype)
        return meta is not None and await permission_checker.check(meta.doc, action, None)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - 403/404 alike: not this user's to act on
        return False


async def source_titles(sources: Iterable[str | None]) -> dict[str, str]:
    """``{source: title}`` - an integration is its app, shown by the app's title
    (``[tool.grunt] title``), else by its name."""
    names = sorted({s for s in sources if s})
    if not names:
        return {}
    rows = await _db.get_all(
        "GruntInstalledApp", filters={"name__in": names}, fields=["name", "title"], limit=None
    )
    titles = {r.name: r.title for r in rows if r.title}
    return {s: titles.get(s) or s for s in names}


async def _labels(doctype: str, fieldnames: Collection[str]) -> dict[str, str]:
    meta = await doctype_registry.get_meta(doctype)
    by_name = {f.fieldname: f.label for f in meta.doc.fields} if meta else {}
    return {f: by_name.get(f) or f for f in fieldnames}


@whitelist(method="GET")
async def list_for(doctype: str, name: str) -> list[dict[str, Any]]:
    """The open suggestions for a document (the reader may read it)."""
    await doc_guard(doctype, name, "read")
    _dt, _user, hidden = await read_guard(doctype)
    rows = await _rows(ref_doctype=doctype, ref_name=name, status=OPEN)
    titles = await source_titles([r.source for r in rows])
    out = []
    for r in rows:
        fields = (r.fields or "").split(",") if r.fields else []
        if hidden and any(f in hidden for f in fields):
            continue  # a field the reader may not see - not even its proposed value
        out.append(
            {
                "name": r.name,
                "kind": r.kind,
                "fields": fields,
                "labels": await _labels(doctype, fields),
                "current_value": r.current_value,
                "proposed_value": r.proposed_value,
                "note": r.note,
                "source": r.source,
                "source_title": titles.get(r.source) or r.source,
                "created_at": r.created_at,
            }
        )
    return out


@whitelist(method="POST")
async def accept(names: list[str]) -> dict[str, Any]:
    """Apply update suggestions: one ordinary save per document, as the user,
    with the source on the version. ``stale`` - applied although the document
    had changed since the suggestion was made (the form shows the live value
    next to the proposal, so the person accepts knowing it; the list warns)."""
    accepted: list[str] = []
    stale: list[str] = []
    errors: dict[str, str] = {}
    by_doc: dict[tuple[str, str, str], list[Any]] = {}
    for name in names:
        row = await _db.get_doc(DOCTYPE, name)
        if row is None or row.get("status") != OPEN:
            errors[name] = _("The suggestion is no longer open")
        elif row.get("kind") == "Create":
            if not await _may(row["ref_doctype"], "create"):
                errors[name] = _("You may not create this document")
            elif await _create(row, errors):
                accepted.append(name)
        elif row.get("kind") != "Update":
            errors[name] = _("A note is dismissed, not accepted")
        elif not await _may(row["ref_doctype"], "write", row["ref_name"]):
            errors[name] = _("You may not change this document")
        else:
            key = (row["ref_doctype"], row["ref_name"], row["source"])
            by_doc.setdefault(key, []).append(row)

    me = user_id()
    for (doctype, docname, source), rows in by_doc.items():
        try:
            doc = await documents.get_doc(doctype, docname)
        except Exception as e:  # noqa: BLE001 - deleted meanwhile: reported per suggestion
            for row in rows:
                errors[row["name"]] = error_text(e)
            continue
        values: dict[str, Any] = {}
        for row in rows:
            # None - a value the source doesn't know: the document keeps its own.
            values |= {f: v for f, v in (row.get("proposed_value") or {}).items() if v is not None}
        session = require_session()
        try:
            async with session.begin_nested():
                with with_change_source(source):
                    await documents.save_doc(doctype, docname, values)
        except Exception as e:  # noqa: BLE001 - reported per suggestion
            for row in rows:
                errors[row["name"]] = error_text(e)
            continue
        for row in rows:
            current = row.get("current_value") or {}
            if not all(_same(doc.get(f), v) for f, v in current.items()):
                stale.append(row["name"])
            await _set_status(row["name"], ACCEPTED, me)
            accepted.append(row["name"])
    return {"accepted": accepted, "stale": stale, "errors": errors}


async def _create(row: Any, errors: dict[str, str]) -> str | None:
    """The document a create suggestion proposes, made as the user, and the
    suggestion accepted with it (``None`` - refused; the reason is in *errors* -
    the person opens the form instead).

    The suggestion is claimed first, based on the copy read: a request that
    accepted it meanwhile wins, and no second document is made."""
    session = require_session()
    try:
        async with session.begin_nested():
            claim = {"status": ACCEPTED, "resolved_at": _now(), "resolved_by": user_id()}
            await _write(row["name"], {**claim, "__base_modified_at": row.get("modified_at")})
            with with_change_source(row["source"]):
                doc = await documents.new_doc(row["ref_doctype"], row.get("proposed_value") or {})
            await _write(row["name"], {"ref_name": str(doc["name"])})
    except Exception as e:  # noqa: BLE001 - reported per suggestion
        errors[row["name"]] = error_text(e)
        return None
    return str(doc["name"])


@whitelist(method="POST")
async def reject(names: list[str]) -> int:
    """Reject suggestions (dismiss notes) the user may act on; returns how many."""
    me = user_id()
    done = 0
    for name in names:
        row = await _db.get_doc(DOCTYPE, name)
        if row is None or row.get("status") != OPEN:
            continue
        action = "create" if row.get("kind") == "Create" else "write"
        if not await _may(row["ref_doctype"], action, row.get("ref_name")):
            continue
        await _set_status(name, REJECTED, me)
        done += 1
    return done


@whitelist(method="POST")
async def mark_created(name: str, doc_name: str) -> None:
    """A create suggestion was carried out: *doc_name* is the new document."""
    row = await _db.get_doc(DOCTYPE, name)
    if row is None or row.get("kind") != "Create" or row.get("status") != OPEN:
        return
    if not await _may(row["ref_doctype"], "create"):
        raise forbidden(_("You may not create this document"))
    await doc_guard(row["ref_doctype"], doc_name, "read")
    created = await _db.get_doc(row["ref_doctype"], doc_name)
    if not (
        created is not None
        and created.get("created_at")
        and row.get("created_at")
        and created.get("owner") == user_id()
        and _moment_of(created["created_at"]) >= _moment_of(row["created_at"])
    ):
        raise forbidden(_("This document was not created for the suggestion"))
    await _write(
        name,
        {"status": ACCEPTED, "ref_name": doc_name, "resolved_at": _now(), "resolved_by": user_id()},
    )


# Suggestions follow their document (core_hooks "*") ----------------------------


async def outdate_on_save(doc: dict[str, Any], doctype: str) -> None:
    """A person set the document to what a suggestion proposes: it's done."""
    if doctype == DOCTYPE or not has_sources(doctype):
        return
    rows = await _rows(ref_doctype=doctype, ref_name=doc.get("name"), status=OPEN, kind="Update")
    for r in rows:
        # A value the source doesn't know (None in a group) - whatever the person set.
        known = {f: v for f, v in (r.proposed_value or {}).items() if v is not None}
        if known and all(_same(doc.get(f), v) for f, v in known.items()):
            await _set_status(r.name, OUTDATED)


async def drop_on_delete(doc: dict[str, Any] | str, doctype: str) -> None:
    """The document is gone: its open suggestions are outdated; accepted and
    rejected ones stay as history. Only DocTypes integrations write to."""
    if doctype == DOCTYPE or not has_sources(doctype):
        return
    name = doc if isinstance(doc, str) else doc.get("name")
    if not name:
        return
    for r in await _rows(ref_doctype=doctype, ref_name=name, status=OPEN):
        await _set_status(r.name, OUTDATED)
