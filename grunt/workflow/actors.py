"""Who acts on a workflow document - for the recipients of transition notifications.

* :func:`previous_actor` - who performed the latest workflow action on the
  document (e.g. the author who sent it for review, when a reviewer sends it back);
* :func:`next_actors` - users who can take the next step: they hold a role
  allowed on a button transition out of the current state (the author not, on
  a ``deny_self_approval`` one) *and* can read this
  very document (role permissions, ``match`` rules and User Permissions - so a
  section moderator hears only about their own sections).

Used by the ``Previous actor`` / ``Next actors`` recipient rows of a
``Notification`` (:mod:`grunt.notification.rules`).
"""

from typing import Any

from grunt.activity.doctypes.ActivityLog.activity_log import ActivityLog
from grunt.db.api import db
from grunt.i18n import N_
from grunt.local import require_session, system_context
from grunt.metadata.registry import doctype_registry
from grunt.permissions.perms import ALL, user_perms
from grunt.workflow.transition import is_self_approval, user_may_take
lazy from grunt.permissions.access import RoleAccess
lazy from grunt.permissions.rbac import permission_checker
lazy from grunt.permissions.roles import role_holders
lazy from grunt.permissions.scopes import doc_in_scopes
lazy from grunt.workflow import approvals
lazy from grunt.workflow.registry import get_active_workflow

# The text of a transition notification (migration 0024 writes it into the rules
# it makes; apps ship it in their standard rules) - marked here so the core's
# catalog keeps its translations.
TRANSITION_STRINGS = (N_("%(user)s: “%(action)s” — %(from)s → %(to)s"), N_("Comment:"))


async def next_actors(doctype: str, doc: dict[str, Any]) -> list[str]:
    """Users who can take a button transition out of *doc*'s current state."""

    workflow = await get_active_workflow(doctype)
    if not workflow:
        return []
    state = doc.get(workflow.state_field)
    # Who has approved may still send it back, but is not waited for.
    here = [
        t
        for t in workflow.transitions
        if t.from_state == state and not t.on_edit and not t.is_rejection
    ]
    named = [t for t in here if t.approvers_field]
    transitions = [t for t in here if not t.approvers_field]
    result = await _named_actors(doctype, doc, named) if named else []
    roles = {r for t in transitions for r in t.allowed_roles}
    if not roles:
        return result

    meta = await doctype_registry.get_meta(doctype)
    if meta is None:
        return result
    owner = await stored_owner(doctype, doc, transitions)
    holders = await role_holders(roles)
    for holder in holders:
        user = holder["user"]
        if user in result:
            continue
        # Of several approvals by role - only who has not given theirs.
        open_ = [
            t
            for t in transitions
            if not approvals.needs_approvals(t)
            or await approvals.may_approve(doctype, doc, t, user)
        ]
        if open_ and await may_act(meta, user, holder["roles"], open_, doc, owner=owner):
            result.append(user)
    return result


async def _named_actors(doctype: str, doc: dict[str, Any], named: list[Any]) -> list[str]:
    """The approvers the document names who have not decided yet and can read
    it: one named through a link that changed gets access with the next save."""
    meta = await doctype_registry.get_meta(doctype)
    owner = await stored_owner(doctype, doc, named)
    waiting = [
        user
        for t in named
        for user in (await approvals.status(doctype, doc, t)).waiting
        if not is_self_approval(t, owner, user)
    ]
    return [
        user
        for user in dict.fromkeys(waiting)
        if await permission_checker.check(meta, "read", doc, user=user)
    ]


async def may_act(
    meta: Any,
    user: str,
    held_roles: dict[str, Any],
    transitions: list[Any],
    doc: dict[str, Any],
    *,
    owner: str | None,
    by_role_only: bool = False,
) -> bool:
    """Whether *user* (a ``User`` id), holding *held_roles* (``{role: scopes}``, from
    :func:`role_holders`), can take one of *transitions* on *doc*: a role of
    the transition held for this document (a scoped role only within its
    scope), not their own document on a ``deny_self_approval`` one (*owner*
    from :func:`stored_owner`), and read access to it. *by_role_only* - a user
    holding every permission still needs the role here (the "awaiting my
    action" inbox)."""
    access = RoleAccess(meta, user, [])
    held = [
        role
        for role, scopes in held_roles.items()
        if not scopes or await doc_in_scopes(access, scopes, doc)
    ]
    unrestricted = not by_role_only and ALL in await user_perms(user)
    if not any(
        user_may_take(t, held, unrestricted=unrestricted) and not is_self_approval(t, owner, user)
        for t in transitions
    ):
        return False
    return await permission_checker.check(meta, "read", doc, user=user)


async def stored_owner(doctype: str, doc: dict[str, Any], transitions: list[Any]) -> str | None:
    """The document's author as stored - for ``deny_self_approval``. Not read
    off *doc*: a permission rule may hide ``owner`` from the user reading it,
    and a missing owner must not let the author approve. ``None`` (no query)
    when none of *transitions* denies self-approval."""
    if not any(t.deny_self_approval for t in transitions):
        return None
    if not doc.get("name"):
        return doc.get("owner")
    return await db.get_value(doctype, doc["name"], "owner")


async def previous_actor(doctype: str, doc_id: str) -> str | None:
    """Who performed the latest workflow action on the document (before the current one)."""
    session = require_session()
    async with system_context(session):
        rows = await db.get_all(
            ActivityLog,
            filters={"ref_doctype": doctype, "doc_id": doc_id, "action": "Workflow"},
            fields=["user"],
            order_by="created_at",
            order="desc",
            limit=1,
        )
    return rows[0].user if rows else None


async def state_label(doctype: str, state: str | None) -> str:
    """The label a workflow state is shown with (its name when it has none)."""

    workflow = await get_active_workflow(doctype)
    found = next((s for s in workflow.states if s.state == state), None) if workflow else None
    return (found.label if found and found.label else state) or "—"
