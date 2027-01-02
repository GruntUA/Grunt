"""Write-pipeline checks for DocTypes with an active workflow.

Called from grunt/document/mixins/lifecycle.py. Outside a transition (see
:func:`grunt.workflow.transition.current_transition`):

* the state field can't be set to anything but the initial state on create,
  and can't be changed on update - only transitions move it;
* an ``on_edit`` transition available to the user turns an edit into that
  transition (e.g. an edited published page goes back to review);
* otherwise a state's ``edit_roles`` decides who may edit or delete; a user
  whose edits are ``on_edit`` transitions can't delete in that state.

The internal system user (fixtures, imports, migrations) is exempt from all of it.

:func:`final_state_errors` is not a guard but validation and holds for everyone,
transitions included: fields ``required_on_final`` must be filled in a final state.
"""

from datetime import date, datetime
from typing import Any

from fastapi import HTTPException, status

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.errors import not_found
from grunt.i18n import _
from grunt.metadata.registry import doctype_registry
from grunt.permissions.perms import ALL, user_perms
from grunt.permissions.roles import get_roles
lazy from grunt.metadata.field import is_physical_fieldtype
lazy from grunt.workflow.engine import state_updates, workflow_engine
lazy from grunt.workflow.registry import get_active_workflow
lazy from grunt.workflow.transition import ActiveTransition, current_transition

# Never compared when deciding whether an edit changed the document.
_SYSTEM_FIELDS = frozenset({"name", "owner", "created_at", "modified_at", "modified_by", "idx"})


def is_exempt(user: str) -> bool:

    return current_transition() is not None or user == SYSTEM_USER_ID


def _norm(value: Any) -> str:
    """Comparable form of a field value as the DB returns it or a form sends it back."""

    if value is None:
        return ""
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, datetime):
        value = value.replace(tzinfo=None).isoformat()
    elif isinstance(value, date):
        value = value.isoformat()
    text = str(value).strip()
    # "2026-03-15 09:44:00+00:00" / "...T09:44:00Z" / "...T09:44:00.000" -> one shape.
    if len(text) >= 19 and text[4] == "-" and text[10] in " T" and text[13] == ":":
        text = text[:10] + "T" + text[11:19]
    return text


def _same(a: Any, b: Any) -> bool:
    return _norm(a) == _norm(b)


def _label(workflow: Any, state: str | None) -> str:
    found = next((s for s in workflow.states if s.state == state), None)
    return (found.label if found and found.label else state) or ""


async def check_create(doctype: str, data: dict[str, Any], user: str | None) -> None:
    """A new document starts in the initial state - no other state on create."""

    workflow = await get_active_workflow(doctype)
    if not workflow or user is None or is_exempt(user):
        return
    value = data.get(workflow.state_field)
    initial = next((s.state for s in workflow.states if s.is_initial), None)
    if value not in (None, "") and initial is not None and not _same(value, initial):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_("A new document starts in the “%(state)s” state")
            % {"state": _label(workflow, initial)},
        )


async def check_update(
    doctype: str, existing: dict[str, Any], data: dict[str, Any], user: str | None
) -> ActiveTransition | None:
    """Validate an edit; returns the ``on_edit`` transition it turned into, if any.

    For an ``on_edit`` transition, *data* gets the new state (and its
    ``update_field``) - the caller saves it as part of the same update.
    """

    workflow = await get_active_workflow(doctype)
    if not workflow or user is None or is_exempt(user):
        return None
    field = workflow.state_field
    state = existing.get(field)
    if field in data and not _same(data[field], state):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_("The state changes only through workflow actions"),
        )

    changed = any(
        key in existing
        and key not in _SYSTEM_FIELDS
        and key != field
        and not _same(value, existing[key])
        for key, value in data.items()
    )
    if changed:
        meta = await _meta(doctype)
        auto = await workflow_engine.get_available_transitions(meta, existing, user, on_edit=True)
        if auto:
            transition = auto[0]
            data.update(state_updates(workflow, transition.to_state))
            return ActiveTransition(
                doctype=doctype,
                doc_id=existing["name"],
                from_state=state,
                to_state=transition.to_state,
                action=transition.action,
                transition=transition,
                user=user,
            )
    await _check_edit_roles(workflow, state, user)
    return None


async def check_delete(doctype: str, existing: dict[str, Any], user: str | None) -> None:
    """``edit_roles`` govern deletion too; so does ``on_edit`` - whose edits go
    to review can't remove the document without it either."""

    workflow = await get_active_workflow(doctype)
    if not workflow or user is None or is_exempt(user):
        return
    state = existing.get(workflow.state_field)
    await _check_edit_roles(workflow, state, user)
    meta = await _meta(doctype)
    if await workflow_engine.get_available_transitions(meta, existing, user, on_edit=True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_("In the “%(state)s” state the document can't be deleted")
            % {"state": _label(workflow, state)},
        )


async def _check_edit_roles(workflow: Any, state: str | None, user: str | None) -> None:
    found = next((s for s in workflow.states if s.state == state), None)
    if not found or not found.edit_roles:
        return
    roles = set(await get_roles(user))
    if roles.intersection(found.edit_roles) or ALL in await user_perms(user):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=_("In the “%(state)s” state the document can't be edited")
        % {"state": _label(workflow, state)},
    )


async def _meta(doctype: str) -> Any:
    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        raise not_found(_("DocType “%(doctype)s” not found") % {"doctype": doctype})
    return meta.doc


async def final_state_errors(
    doctype: Any, data: dict[str, Any], existing: dict[str, Any] | None = None
) -> list[str]:
    """Fields ``required_on_final`` left empty in a final workflow state.

    *doctype* is the DocType model, *data* the values being written and
    *existing* the stored document (``None`` on create). Entering a final state
    - a transition, an ``on_edit`` one, a document created in it - checks every
    such field of the resulting document; an edit of a document already in a
    final state refuses only clearing a stored value (see :func:`_required_now`).
    Rows of child tables count likewise (``items: Row 2: ...``); MultiLink and
    table fields need an item. Errors are ``fieldname: message``, as from
    :func:`grunt.document.validation._validate_data`.
    """

    workflow = await get_active_workflow(doctype.name)
    if not workflow:
        return []
    field = workflow.state_field
    if existing is None:
        # A new document without a state starts in the initial one.
        initial = next((s.state for s in workflow.states if s.is_initial), None)
        before, state = None, data.get(field) or initial
    else:
        before = existing.get(field)
        state = data.get(field, before)
    final = next((s for s in workflow.states if s.is_final and _same(s.state, state)), None)
    if final is None:
        return []
    entering = existing is None or not _same(state, before)
    label = final.label or final.state
    stored = existing or {}
    errors: list[str] = []
    for df in doctype.fields:
        table = df.has_trait("table")
        listed = table or df.fieldtype == "MultiLink"
        if not listed and not is_physical_fieldtype(df.fieldtype):
            continue
        written = df.fieldname in data
        if not entering and not written:
            continue
        value = data[df.fieldname] if written else stored.get(df.fieldname)
        if df.required_on_final and _empty(value) and _required_now(df, entering, existing):
            errors.append(f"{df.fieldname}: {_missing(df, label)}")
        if table and isinstance(value, list) and value:
            before_rows = None if entering else stored.get(df.fieldname)
            errors.extend(await _row_errors(df, value, before_rows, label))
    return errors


def _required_now(df: Any, entering: bool, existing: dict[str, Any] | None) -> bool:
    """Entering the final state - required (a new document's default fills it);
    staying there - only clearing a stored value is refused: the form sends the
    whole document, and one closed before the flag was set stays editable."""
    if existing is None:
        return df.default is None
    return entering or not _empty(existing.get(df.fieldname))


async def _row_errors(table: Any, rows: list[Any], before_rows: Any, state: str) -> list[str]:
    """Rows with a ``required_on_final`` field empty. *before_rows* - the stored
    rows when the document stays in the final state: a stored row may stay as
    empty as it was, a new one must be complete."""
    child = await doctype_registry.get(table.options) if table.options else None
    if child is None:
        return []
    fields = [f for f in child.fields if f.required_on_final and f.default is None]
    if not fields:
        return []
    stored: dict[Any, dict[str, Any]] | None = None
    if before_rows is not None:
        stored = {r.get("name"): r for r in before_rows if isinstance(r, dict) and r.get("name")}
    errors: list[str] = []
    for idx, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        old = stored.get(row.get("name")) if stored is not None else None
        for df in fields:
            if not _empty(row.get(df.fieldname)):
                continue
            if old is not None and _empty(old.get(df.fieldname)):
                continue
            message = _("Row %(idx)s: %(error)s") % {"idx": idx, "error": _missing(df, state)}
            errors.append(f"{table.fieldname}: {message}")
    return errors


def _empty(value: Any) -> bool:
    """Not filled in - a table (or MultiLink) without rows counts as empty too."""
    return value is None or value == "" or value == []


def _missing(df: Any, state: str) -> str:
    return _("Field “%(label)s” is required in the “%(state)s” state") % {
        "label": _(df.label or df.fieldname),
        "state": _(state),
    }
