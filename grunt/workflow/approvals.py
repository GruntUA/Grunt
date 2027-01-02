"""Transitions that wait for the approval of several people.

A transition with ``approvers_field`` (a path from the document to users),
``approvals_needed`` above 1 or ``is_rejection`` is *collected*: every press of
its button stores a ``WorkflowApproval`` row, and the state changes with the
last one needed (a rejection needs one).

Approvals count within a round. A round ends when the document leaves the
state (``closed_at``) or is edited (``cancelled_at``) - nobody's approval holds
for a text they have not seen. Rows of earlier rounds stay, for the sheet.

Here: the settings and the stored decisions. What a save does to them is in
:mod:`grunt.workflow.approval_rounds`, the button in :mod:`grunt.workflow.engine`.
"""

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any, NamedTuple

from sqlalchemy import func, select, update

from grunt.auth.user_display import user_names
from grunt.db.api import db
from grunt.i18n import _
from grunt.local import as_system, require_session
from grunt.log import log
from grunt.metadata.field import get_storage_class, is_numeric_fieldtype
from grunt.metadata.registry import doctype_registry
from grunt.permissions.access import RoleAccess
from grunt.permissions.perms import ALL, user_perms
from grunt.permissions.roles import get_role_rows, role_scopes
from grunt.permissions.scopes import doc_in_scopes
from grunt.workflow.registry import get_active_workflow
lazy from grunt.document.api import documents
lazy from grunt.document.meta import Meta
lazy from grunt.errors import throw
lazy from grunt.metadata.doctype import WorkflowTransition
lazy from grunt.metadata.field import DocField
lazy from grunt.workflow.registry import ResolvedWorkflow

DOCTYPE = "WorkflowApproval"
APPROVED, REJECTED = "Approved", "Rejected"


class ApprovalStatus(NamedTuple):
    needed: int
    approved: list[str]
    waiting: list[str]  # named approvers who have not decided; empty for role holders

    @property
    def complete(self) -> bool:
        return self.needed > 0 and len(self.approved) >= self.needed


def needs_approvals(transition: WorkflowTransition) -> bool:
    """Whether the transition is collected rather than applied at once."""
    return (
        bool(transition.approvers_field)
        or transition.approvals_needed > 1
        or transition.is_rejection
    )


def collected(workflow: ResolvedWorkflow, state: Any) -> list[WorkflowTransition]:
    """The collected transitions out of *state*."""
    return [t for t in workflow.transitions if t.from_state == state and needs_approvals(t)]


# --- who approves -----------------------------------------------------------


async def holds_role(
    doctype: str, doc: dict[str, Any], transition: WorkflowTransition, user: str
) -> bool:
    """Whether *user* may take a collected transition that names nobody: a role
    of it, held for this very document. The workflow saves past the document's
    write permission then, so a role held for another department isn't enough."""
    if ALL in await user_perms(user):
        return True
    rows = [r for r in await get_role_rows(user) if r["role_name"] in transition.allowed_roles]
    scopes = role_scopes(rows)
    access = RoleAccess(await doctype_registry.get(doctype), user, [])
    for role in {r["role_name"] for r in rows}:
        if role not in scopes or await doc_in_scopes(access, scopes[role], doc):
            return True
    return False


async def _walk(doctype: str, path: str) -> list[Any]:
    """The field of every step of *path*; the last is a Link to User.
    ``ValueError`` with the reason otherwise."""
    fields: list[Any] = []
    current: str | None = doctype
    for i, step in enumerate(path.split(".")):
        meta = await doctype_registry.get_meta(current) if current else None
        field = meta.get_field(step) if meta else None
        if field is None:
            raise ValueError(_("there is no field “%(field)s”") % {"field": step})
        if not (field.fieldtype == "Link" or (i == 0 and field.has_trait("table"))):
            raise ValueError(_("“%(field)s” is not a link") % {"field": step})
        fields.append(field)
        current = field.options
    if fields[-1].fieldtype != "Link" or fields[-1].options != "User":
        raise ValueError(_("the path has to end in a link to a user"))
    return fields


async def approvers(doctype: str, doc: dict[str, Any], transition: WorkflowTransition) -> list[str]:
    """``User`` ids the document names for *transition*, without repeats."""
    path = transition.approvers_field
    if not path:
        return []
    try:
        fields = await _walk(doctype, path)
    except ValueError:
        # The DocType changed after the workflow was saved: nobody may take it.
        log.warning("workflow.approvers_field_broken", doctype=doctype, path=path)
        return []
    steps = path.split(".")
    with as_system():
        value = doc.get(steps[0])
        if steps[0] not in doc and doc.get("name"):  # a list row carries no tables
            value = (await documents.get_doc(doctype, str(doc["name"]))).get(steps[0])
        if fields[0].has_trait("table"):
            found = [row.get(steps[1]) for row in value or []]
            links, rest = fields[1:], steps[2:]
        else:
            found = [value]
            links, rest = fields, steps[1:]
        for link, step in zip(links, rest, strict=False):
            found = [await db.get_value(link.options, v, step) for v in found if v]
    return list(dict.fromkeys(str(v) for v in found if v))


async def documents_naming(
    workflow: ResolvedWorkflow,
    doctype: str,
    transition: WorkflowTransition,
    user: str,
    *,
    limit: int,
    among: Iterable[str] | None = None,
) -> dict[str, str | None]:
    """Documents in the transition's state that name *user*, who has not decided
    yet: ``{name: owner}``, the latest first. *among* - only of these."""
    steps = str(transition.approvers_field).split(".")
    try:
        fields = await _walk(doctype, ".".join(steps))
    except ValueError:
        return {}
    metas = [
        await doctype_registry.get_meta(name)
        for name in (doctype, *(f.options for f in fields[:-1]))
    ]
    if any(m is None or not m.has_table for m in metas):
        return {}
    tables = [m.table for m in metas if m is not None]
    # The path from its end: each step keeps the rows that lead to the user.
    where = tables[-1].c[steps[-1]] == user
    for i in range(len(fields) - 2, -1, -1):
        target = tables[i + 1]
        if fields[i].has_trait("table"):
            rows = select(target.c.parent_name).where(
                where, target.c.parent_doctype == doctype, target.c.parent_field == steps[i]
            )
            where = tables[i].c.name.in_(rows)
        else:
            where = tables[i].c[steps[i]].in_(select(target.c.name).where(where))
    docs, decided = tables[0], await _table()
    stmt = (
        select(docs.c.name, docs.c.owner)
        .where(where, docs.c[workflow.state_field] == transition.from_state)
        .where(
            docs.c.name.not_in(
                select(decided.c.doc_id)
                .where(decided.c.ref_doctype == doctype, decided.c.user == user)
                .where(decided.c.state == transition.from_state)
                .where(decided.c.action == transition.action)
                .where(decided.c.cancelled_at.is_(None), decided.c.closed_at.is_(None))
            )
        )
        .order_by(docs.c.modified_at.desc())
        .limit(limit)
    )
    if among is not None:
        stmt = stmt.where(docs.c.name.in_(list(among)))
    return {r.name: r.owner for r in await require_session().execute(stmt)}


async def decided_by(doctype: str, user: str) -> set[tuple[str, str, str]]:
    """*user*'s decisions in the current rounds: ``(document, state, action)``."""
    table = await _table()
    stmt = (
        select(table.c.doc_id, table.c.state, table.c.action)
        .where(table.c.ref_doctype == doctype, table.c.user == user)
        .where(table.c.cancelled_at.is_(None), table.c.closed_at.is_(None))
    )
    return {(r.doc_id, r.state, r.action) for r in await require_session().execute(stmt)}


async def validate_workflow(doctype: str, transitions: Iterable[Any]) -> None:
    """Refuse approval settings that can't work, naming the transition."""
    for t in transitions:
        problem = await _problem(doctype, t)
        if problem:
            throw(
                _("Transition “%(action)s”: %(problem)s")
                % {"action": t.action, "problem": problem},
                "VALIDATION_ERROR",
            )


async def _problem(doctype: str, t: WorkflowTransition) -> str | None:
    if t.approvals_needed < 0:
        return _("the number of approvals can't be negative")
    if not needs_approvals(t):
        return None
    if t.is_rejection and t.approvals_needed > 1:
        return _("one person is enough to reject")
    if not t.approvers_field and not t.allowed_roles:
        return _("say who decides: the approvers field or the allowed roles")
    if t.to_state == t.from_state:
        return _("approvals have to lead to another state")
    if t.on_edit:
        return _("a transition applied on edit can't wait for approvals")
    if t.prompt_fields and t.approvals_needed != 1 and not t.is_rejection:
        return _("dialog fields can't be combined with several approvals")
    if t.approvers_field and await doctype_registry.get_meta(doctype) is not None:
        try:
            await _walk(doctype, t.approvers_field)
        except ValueError as exc:
            return str(exc)
    return None


# --- what has been decided --------------------------------------------------


async def _table() -> Any:
    meta = await doctype_registry.get_meta(DOCTYPE)
    assert meta is not None  # a core DocType
    return meta.table


async def _live(
    doctype: str, doc_id: str, state: Any, *, lock: bool = False
) -> list[dict[str, Any]]:
    """Decisions of the current round. *lock* reads what is committed now, not
    the transaction's snapshot (MySQL)."""
    table = await _table()
    stmt = (
        select(table.c.name, table.c.action, table.c.user, table.c.round)
        .where(table.c.ref_doctype == doctype, table.c.doc_id == doc_id)
        .where(table.c.state == str(state or ""))
        .where(table.c.cancelled_at.is_(None), table.c.closed_at.is_(None))
        .order_by(table.c.decided_at)
    )
    if lock:
        stmt = stmt.with_for_update()
    return [dict(r) for r in (await require_session().execute(stmt)).mappings()]


async def status(
    doctype: str, doc: dict[str, Any], transition: WorkflowTransition, *, lock: bool = False
) -> ApprovalStatus:
    """Where *transition* stands on *doc*. Someone taken off the list no longer counts."""
    rows = (
        await _live(doctype, str(doc["name"]), transition.from_state, lock=lock)
        if doc.get("name")
        else []
    )
    decided = list(dict.fromkeys(r["user"] for r in rows if r["action"] == transition.action))
    needed = 1 if transition.is_rejection else transition.approvals_needed
    if not transition.approvers_field:
        return ApprovalStatus(needed, decided, [])
    named = await approvers(doctype, doc, transition)
    return ApprovalStatus(
        needed or len(named),
        [u for u in named if u in decided],
        [u for u in named if u not in decided],
    )


async def may_approve(
    doctype: str, doc: dict[str, Any], transition: WorkflowTransition, user: str
) -> bool:
    """Whether *user* is still to decide on a collected transition. Roles are
    checked by the caller when the transition names nobody."""
    current = await status(doctype, doc, transition)
    if transition.approvers_field:
        return user in current.waiting
    return user not in current.approved


async def lock_document(doctype: str, doc_id: str, state_field: str) -> tuple[Any, Any] | None:
    """Lock the document for a decision; its state and ``modified_at`` as
    committed now, or ``None`` when it isn't kept in a table."""
    meta = await doctype_registry.get_meta(doctype)
    if meta is None or not meta.has_table:
        return None
    table = meta.table
    stmt = select(table.c[state_field], table.c.modified_at).where(table.c.name == doc_id)
    row = (await require_session().execute(stmt.with_for_update())).first()
    return (row[0], row[1]) if row else None


def _dedup_key(doctype: str, doc_id: str, state: str, round_: int, action: str, user: str) -> str:
    """One decision per person, round and transition - two clicks at once included."""
    key = "\n".join((doctype, doc_id, state, str(round_), action, user))
    return hashlib.sha256(key.encode()).hexdigest()


async def decide(
    doctype: str,
    doc: dict[str, Any],
    transition: WorkflowTransition,
    user: str,
    comment: str | None,
) -> ApprovalStatus:
    """Store *user*'s decision and return where the transition stands now."""
    doc_id, state = str(doc["name"]), transition.from_state
    live = await _live(doctype, doc_id, state, lock=True)
    round_ = live[0]["round"] if live else await _last_round(doctype, doc_id, state) + 1
    with as_system():
        await documents.new_doc(
            DOCTYPE,
            {
                "ref_doctype": doctype,
                "doc_id": doc_id,
                "state": state,
                "action": transition.action,
                "round": round_,
                "user": user,
                "decision": REJECTED if transition.is_rejection else APPROVED,
                "comment": comment,
                "decided_at": datetime.now(UTC),
                "dedup_key": _dedup_key(doctype, doc_id, state, round_, transition.action, user),
            },
        )
    return await status(doctype, doc, transition, lock=True)


async def _last_round(doctype: str, doc_id: str, state: str) -> int:
    table = await _table()
    stmt = select(func.max(table.c.round)).where(
        table.c.ref_doctype == doctype, table.c.doc_id == doc_id, table.c.state == state
    )
    return (await require_session().execute(stmt)).scalar() or 0


async def end_round(doctype: str, doc_id: str, state: Any, column: str) -> set[str]:
    """Stamp the current round's decisions; returns the transitions (actions)
    they were on."""
    live = await _live(doctype, doc_id, state, lock=True)
    if live:
        table = await _table()
        stmt = update(table).where(table.c.name.in_([r["name"] for r in live]))
        await require_session().execute(stmt.values({column: datetime.now(UTC)}))
    return {r["action"] for r in live}


async def rename_approvals(doctype: str, old_id: str, new_id: str) -> None:
    """The document got another id: its decisions follow, unique keys included -
    a later document of the old id starts clean. An account got one: the keys of
    its decisions follow (the link to it already does)."""
    table = await _table()
    session = require_session()
    about = (table.c.ref_doctype == doctype) & (table.c.doc_id == old_id)
    if doctype == "User":
        about |= table.c.user == new_id
    for r in (await session.execute(select(table).where(about))).mappings().all():
        moved = (r["ref_doctype"], r["doc_id"]) == (doctype, old_id)
        doc_id = new_id if moved else r["doc_id"]
        key = _dedup_key(r["ref_doctype"], doc_id, r["state"], r["round"], r["action"], r["user"])
        change = update(table).where(table.c.name == r["name"])
        await session.execute(change.values(doc_id=doc_id, dedup_key=key))


async def drop_approvals(
    *, doctype: str | None = None, doc_id: str | None = None, doc: Any = None, **kwargs: Any
) -> None:
    """``after_delete`` hook: a deleted document's decisions go with it."""
    ref = doc_id or (doc.get("name") if isinstance(doc, dict) else None)
    if not doctype or not ref or doctype == DOCTYPE:
        return
    with as_system():
        await db.delete(DOCTYPE, {"ref_doctype": doctype, "doc_id": str(ref)})


# --- what an edit changed ---------------------------------------------------


async def changed_content(
    meta: Meta,
    before: dict[str, Any],
    after: dict[str, Any],
    people: Mapping[str, Collection[str]] = MappingProxyType({}),
) -> set[str]:
    """Fields of the DocType whose stored content differs. Table rows are
    compared by their own fields, MultiLinks without regard to order.

    *people* - who approves is not content: the columns of each table that name
    the approvers (the rest of the row still counts), or a link field as a whole."""
    changed = set()
    for field in meta.get_content_fields():
        key = field.fieldname
        if key not in before or key not in after:
            continue
        old, new = before[key], after[key]
        if field.has_trait("table"):
            row_meta = await doctype_registry.get_meta(field.options or "")
            if row_meta is None:
                continue
            old, new = (_rows(row_meta, rows, people.get(key)) for rows in (old, new))
        elif key in people:
            continue
        elif field.fieldtype == "MultiLink":
            old, new = (sorted(map(str, value or [])) for value in (old, new))
        else:
            old, new = _content(field, old), _content(field, new)
        if old != new:
            changed.add(key)
    return changed


def _rows(meta: Meta, rows: Any, people: Collection[str] | None) -> list[dict[str, Any]]:
    fields = [f for f in meta.get_content_fields() if f.fieldname not in (people or ())]
    found = [{f.fieldname: _content(f, row.get(f.fieldname)) for f in fields} for row in rows or []]
    if people is None:
        return found
    # Adding or removing a person whose row says nothing else changes no content.
    return [row for row in found if any(v is not None for v in row.values())]


def _content(field: DocField, value: Any) -> Any:
    """*value* in one form, whether read from the database or written. Only by
    the field's type: a text that looks like a number or a date stays a text."""
    if value is None or value == "":
        return None
    storage = get_storage_class(field.fieldtype)
    if isinstance(value, dict | list | tuple) or field.fieldtype == "JSON":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return value
        return json.dumps(value, sort_keys=True, default=str)
    if storage == "boolean":
        return True if value in (True, "1", "true", "True") else None
    if is_numeric_fieldtype(field.fieldtype):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return str(value)
    if storage == "datetime" and isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return value.isoformat() if isinstance(value, date) else str(value)


# --- what people see --------------------------------------------------------


async def approval_rows(doctype: str, doc_id: str) -> list[dict[str, Any]]:
    """Every decision on the document, oldest first, for the sheet and a print
    format (``approvals``). The caller has checked access to the document."""
    with as_system():
        rows = await db.get_all(
            DOCTYPE,
            filters={"ref_doctype": doctype, "doc_id": doc_id},
            fields=[
                "state",
                "action",
                "round",
                "user",
                "decision",
                "comment",
                "decided_at",
                "cancelled_at",
                "closed_at",
            ],
            order_by="decided_at",
            order="asc",
            limit=None,
        )
    names = await user_names(r["user"] for r in rows)
    return [{**r, "full_name": names.get(r["user"]) or r["user"]} for r in rows]


async def sidebar_rows(doctype: str, doc_id: str, doc: Any) -> list[dict[str, Any]]:
    """The "Approvals" section: who has decided and who is waited for; once the
    document has moved on, the decisions that moved it."""
    workflow = await get_active_workflow(doctype)
    if workflow is None or not any(map(needs_approvals, workflow.transitions)):
        return []
    rows = await approval_rows(doctype, doc_id)
    waiting = [t for t in collected(workflow, doc.get(workflow.state_field)) if not t.is_rejection]
    if not waiting:
        closed = [r for r in rows if r["closed_at"]]
        last = closed[-1] if closed else None
        return [
            _decision_row(r)
            for r in closed
            if last and (r["state"], r["round"]) == (last["state"], last["round"])
        ]
    live = [r for r in rows if not r["closed_at"] and not r["cancelled_at"]]
    out: list[dict[str, Any]] = []
    for t in waiting:
        current = await status(doctype, dict(doc), t)
        out.append({"label": t.action, "value": f"{len(current.approved)} / {current.needed}"})
        decided = {r["user"]: r for r in live if r["action"] == t.action}
        people = [*current.approved, *current.waiting]
        names = await user_names(people)
        with as_system():
            idle = await db.get_all(
                "User", filters={"name__in": people, "is_active": False}, pluck="name", limit=None
            )
        for user in people:
            if user in decided:
                out.append(_decision_row(decided[user]))
            elif user in idle:
                out.append(_row(names.get(user) or user, _("No active account"), "red"))
            else:
                out.append(_row(names.get(user) or user, _("Waiting"), "orange"))
    return out


def _decision_row(row: dict[str, Any]) -> dict[str, Any]:
    rejected = row["decision"] == REJECTED
    text = _("Rejected") if rejected else _("Approved")
    when = row["decided_at"]
    return {
        **_row(row["full_name"], text, "red" if rejected else "green"),
        "datetime": when.isoformat() if isinstance(when, datetime) else when,
        "tooltip": row["comment"] or None,
    }


def _row(label: str, value: str, indicator: str) -> dict[str, Any]:
    return {"label": label, "value": value, "indicator": indicator}
