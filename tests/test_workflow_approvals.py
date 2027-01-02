"""Workflow transitions that wait for the approval of several people (#362)."""

import asyncio
from typing import Any

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

import grunt
from grunt.api.v1.document import workflow as workflow_api
from grunt.api.v1.document.export import print as print_document
from grunt.api.v1.meta import save_doctype
from grunt.document.base import Document
from grunt.document.registry import document_registry
from grunt.errors import ApplicationError
from grunt.hooks import DOC_EVENT_REGISTRY, on_doc
from grunt.i18n import translation_service
from grunt.metadata.doctype import WorkflowTransition
from grunt.metadata.dump import dump_doctype
from grunt.metadata.registry import doctype_registry
from grunt.print.renderer import render_print_html
from grunt.workflow import approvals
from grunt.workflow.actors import next_actors
from grunt.workflow.inbox import awaiting_actions
from grunt.workflow.registry import clear_cache
from grunt.workflow.transition import current_transition

pytestmark = pytest.mark.asyncio

ERRORS = (ApplicationError, HTTPException)
AUTHOR, ANN, BOB, CAT = (f"{n}@grunt.example.com" for n in ("author", "ann", "bob", "cat"))
EDITOR, EDITOR2 = "editor@grunt.example.com", "editor2@grunt.example.com"
W, E = "ApWriter", "ApEditor"


def _f(fieldname: str, fieldtype: str = "Data", **extra: Any) -> dict[str, Any]:
    return {"fieldname": fieldname, "label": fieldname, "fieldtype": fieldtype, **extra}


PAPER_FIELDS = [
    _f("title"),
    _f("status", "Select", options="Draft\nReview\nRework\nPublished"),
    _f("no", read_only=True),
    _f("amount", "Currency"),
    _f("note", required_on_final=True, default="ok"),
    _f("lines", "Table", options="ApLine"),
    _f("approvers", "Table", options="Approver"),
    _f("boss", "Link", options="ApBoss"),
    _f("data", "JSON"),
    _f("at", "Datetime"),
    _f(
        "reviewer",
        "Link",
        options="User",
        formula="'ann@grunt.example.com' if status == 'Review' else ''",
    ),
]
ALL_ACTIONS = ["read", "write", "create", "delete"]
STATES = [
    {"state": "Draft", "is_initial": True},
    {"state": "Review"},
    {"state": "Rework"},
    {"state": "Published", "is_final": True},
]
APPROVE = {
    "from_state": "Review",
    "to_state": "Published",
    "action": "Approve",
    "approvers_field": "approvers.user",
}
RETURN = {
    "from_state": "Review",
    "to_state": "Rework",
    "action": "Return",
    "approvers_field": "approvers.user",
    "approvals_needed": 1,
    "is_rejection": True,
    "require_comment": True,
}
SEND = [
    {"from_state": s, "to_state": "Review", "action": "Send", "allowed_roles": W}
    for s in ("Draft", "Rework")
]


def _t(**values: Any) -> WorkflowTransition:
    return WorkflowTransition.model_validate(APPROVE | values)


def _as(email: str, *roles: str) -> Any:
    from tests.support import make_user

    return make_user(email, roles=list(roles))


async def _workflow(ctx: Any, *transitions: dict[str, Any]) -> None:
    clear_cache()
    await ctx.new_doc(
        "Workflow",
        {
            "document_type": "ApPaper",
            "workflow_state_field": "status",
            "states": STATES,
            "transitions": [*SEND, *(transitions or (APPROVE, RETURN))],
        },
    )


@pytest_asyncio.fixture
async def paper(ctx, db_session):
    for role in (W, E):
        await ctx.new_doc("Role", {"role_name": role})
    people = ((AUTHOR, W), (ANN, None), (BOB, None), (CAT, None), (EDITOR, E), (EDITOR2, E))
    for email, role in people:
        roles = [{"role_name": role}] if role else []
        await ctx.new_doc(
            "User",
            {
                "name": email,
                "email": email,
                "first_name": "T",
                "last_name": email.split("@")[0],
                "roles": roles,
            },
        )
    for name, fields, extra in (
        ("ApLine", [_f("what"), _f("who", "Link", options="User")], {"is_child": True}),
        ("ApDept", [_f("head", "Link", options="User")], {}),
        (
            "ApBoss",
            [_f("user_id", "Link", options="User"), _f("dept", "Link", options="ApDept")],
            {},
        ),
        (
            "ApPaper",
            PAPER_FIELDS,
            {
                "permissions": [
                    {"role": r, "actions": ALL_ACTIONS} for r in (W, E, "System Manager")
                ],
                "status_field": "status",
                "number_field": "no",
                "number_pattern": ".###",
                "number_on_state": "Published",
            },
        ),
    ):
        await save_doctype(
            doctype_data={
                "name": name,
                "label": name,
                "module": "core",
                "fields": fields,
                **extra,
                "__is_new": True,
            }
        )
    clear_cache()
    await db_session.commit()
    return ctx


def _rows(*users: str) -> list[dict[str, str]]:
    return [{"user": u} for u in users]


# --- who approves -----------------------------------------------------------


async def test_approvers_from_table(paper):
    doc = {"approvers": _rows(ANN, BOB, ANN)}
    assert await approvals.approvers("ApPaper", doc, _t()) == [ANN, BOB]


async def test_approvers_through_links(paper):
    dept = await paper.new_doc("ApDept", {"head": BOB})
    boss = await paper.new_doc("ApBoss", {"user_id": ANN, "dept": dept.name})
    doc = {"boss": boss.name}
    assert await approvals.approvers("ApPaper", doc, _t(approvers_field="boss.user_id")) == [ANN]
    path = _t(approvers_field="boss.dept.head")
    assert await approvals.approvers("ApPaper", doc, path) == [BOB]
    assert await approvals.approvers("ApPaper", {"boss": None}, path) == []


async def test_needed(paper):
    doc = {"name": "x", "status": "Review", "approvers": _rows(ANN, BOB, CAT)}
    assert (await approvals.status("ApPaper", doc, _t())).needed == 3
    assert (await approvals.status("ApPaper", doc, _t(approvals_needed=2))).needed == 2


async def test_plain_transition_needs_none():
    assert not approvals.needs_approvals(_t(approvers_field=None))
    assert not approvals.needs_approvals(_t(approvers_field=None, approvals_needed=1))
    assert approvals.needs_approvals(_t(approvers_field=None, approvals_needed=2))
    assert approvals.needs_approvals(_t())


@pytest.mark.parametrize(
    "bad",
    [
        {"approvers_field": "nobody.user"},
        {"approvers_field": "title"},
        {"approvers_field": "boss"},
        {"approvers_field": "approvers"},
        {"approvals_needed": -1},
        {"on_edit": True},
        {"prompt_fields": "note"},
    ],
)
async def test_workflow_refuses_bad_settings(paper, bad):
    with pytest.raises(ERRORS) as exc:
        await _workflow(paper, APPROVE | bad)
    assert "Approve" in str(getattr(exc.value, "detail", exc.value))


async def test_dialog_fields_go_with_one_approval(paper):
    await _workflow(paper, APPROVE | {"approvals_needed": 1, "prompt_fields": "note"})


async def test_rows_cannot_be_written_by_hand(paper, db_session, engine):
    row = {"ref_doctype": "ApPaper", "doc_id": "x", "state": "Review", "action": "Approve"}
    async with grunt.context(db_session, engine, _as(AUTHOR, "System Manager")):
        with pytest.raises(ERRORS):
            await grunt.new_doc("WorkflowApproval", {**row, "round": 1, "user": ANN})


# --- approving --------------------------------------------------------------


class _Desk:
    """The same document handled by different people."""

    def __init__(self, session: Any, engine: Any) -> None:
        self.session, self.engine = session, engine

    def as_(self, email: str, *roles: str) -> Any:
        return grunt.context(self.session, self.engine, _as(email, *roles))

    async def sent(self, *people: str, **data: Any) -> str:
        async with self.as_(AUTHOR, W):
            doc = await grunt.new_doc(
                "ApPaper", {"title": "Plan", "approvers": _rows(*people), **data}
            )
            await grunt.submit("ApPaper", doc.name, "Send")
        return str(doc.name)

    async def press(
        self, email: str, name: str, action: str = "Approve", *roles: str, **values: Any
    ) -> dict[str, Any]:
        async with self.as_(email, *roles):
            return await grunt.submit("ApPaper", name, action, values or None)

    async def edit(self, name: str, **data: Any) -> dict[str, Any]:
        async with self.as_(AUTHOR, W):
            return await grunt.save_doc("ApPaper", name, data)

    async def buttons(self, email: str, name: str, *roles: str) -> set[str]:
        async with self.as_(email, *roles):
            rows = await workflow_api.get_workflow_transitions("ApPaper", name)
        return {r["action"] for r in rows}


@pytest.fixture
def desk(paper, db_session, engine):
    return _Desk(db_session, engine)


async def _state(name: str) -> str:
    return await grunt.db.get_value("ApPaper", name, "status")


async def _decisions(name: str) -> list[Any]:
    return await grunt.db.get_all(
        "WorkflowApproval",
        filters={"doc_id": name},
        fields=["user", "action", "decision", "round", "comment", "cancelled_at", "closed_at"],
        order_by="created_at",
        order="asc",
    )


async def test_moves_with_the_last_approval(paper, desk):
    seen: list[str | None] = []

    @on_doc("ApPaper", "before_save")
    async def _spy(**kwargs: Any) -> None:
        if (t := current_transition()) and t.action == "Approve":
            seen.append(t.user)

    try:
        await _workflow(paper)
        name = await desk.sent(ANN, BOB)
        await desk.press(ANN, name)
        assert await _state(name) == "Review"
        assert [r["user"] for r in await _decisions(name)] == [ANN]
        await desk.press(BOB, name)
    finally:
        DOC_EVENT_REGISTRY["ApPaper"]["before_save"].clear()
    assert await _state(name) == "Published"
    assert seen == [BOB]
    assert await grunt.db.get_value("ApPaper", name, "modified_by") == BOB
    rows = await _decisions(name)
    assert {r["decision"] for r in rows} == {"Approved"} and all(r["closed_at"] for r in rows)
    log = await grunt.db.get_all(
        "ActivityLog", filters={"doc_id": name, "action": "Workflow"}, fields=["user"]
    )
    assert sorted(r.user for r in log) == [AUTHOR, BOB]
    assert await grunt.db.get_value("ApPaper", name, "no") == "001"


async def test_two_of_three(paper, desk):
    await _workflow(paper, APPROVE | {"approvals_needed": 2})
    name = await desk.sent(ANN, BOB, CAT)
    await desk.press(CAT, name)
    assert await _state(name) == "Review"
    await desk.press(ANN, name)
    assert await _state(name) == "Published"


async def test_role_approvals(paper, desk):
    role_only = {**APPROVE, "approvers_field": None, "approvals_needed": 2, "allowed_roles": E}
    await _workflow(paper, role_only)
    name = await desk.sent()
    await desk.press(EDITOR, name, "Approve", E)
    assert await desk.buttons(EDITOR, name, E) == set()
    with pytest.raises(ERRORS):
        await desk.press(EDITOR, name, "Approve", E)
    await desk.press(EDITOR2, name, "Approve", E)
    assert await _state(name) == "Published"


async def test_only_named_people(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN)
    assert await desk.buttons(CAT, name, "System Manager") == set()
    with pytest.raises(ERRORS):
        await desk.press(CAT, name, "Approve", "System Manager")
    assert await desk.buttons(ANN, name) == {"Approve", "Return"}


async def test_approver_without_roles(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    async with desk.as_(ANN):
        assert (await grunt.get_doc("ApPaper", name)).title == "Plan"
        with pytest.raises(ERRORS):
            await grunt.save_doc("ApPaper", name, {"title": "Mine"})
    async with desk.as_(CAT):
        with pytest.raises(ERRORS):
            await grunt.get_doc("ApPaper", name)
    # An editor reads it anyway - no share for them.
    other = await desk.sent(EDITOR)
    assert not await grunt.db.exists("SharedWith", {"reference_id": other})


async def test_reject_by_one(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    with pytest.raises(ERRORS):
        await desk.press(BOB, name, "Return")
    await desk.press(BOB, name, "Return", __comment="No budget")
    assert await _state(name) == "Rework"
    rows = {r["user"]: r for r in await _decisions(name)}
    assert rows[BOB]["decision"] == "Rejected" and rows[BOB]["comment"] == "No budget"
    assert all(r["closed_at"] for r in rows.values())


async def test_new_round_after_return(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await desk.press(BOB, name, "Return", __comment="x")
    await desk.press(AUTHOR, name, "Send", W)
    await desk.press(BOB, name)
    assert await _state(name) == "Review"
    await desk.press(ANN, name)
    assert await _state(name) == "Published"
    assert [r["round"] for r in await _decisions(name)] == [1, 1, 2, 2]


@pytest.mark.parametrize(
    ("change", "people", "said"),
    [
        ({}, (), "Approve"),
        ({}, (ANN, BOB), "bob"),  # deactivated below
        ({"approvals_needed": 3}, (ANN, CAT), "3"),
        ({"deny_self_approval": True}, (ANN, AUTHOR), "author"),
    ],
)
async def test_entry_refused(paper, desk, change, people, said):
    await _workflow(paper, APPROVE | change)
    await grunt.db.set_value("User", BOB, "is_active", False)
    async with desk.as_(AUTHOR, W):
        doc = await grunt.new_doc("ApPaper", {"title": "x", "approvers": _rows(*people)})
        with pytest.raises(ERRORS) as exc:
            await grunt.submit("ApPaper", doc.name, "Send")
    assert said in str(getattr(exc.value, "detail", exc.value))
    assert await _state(doc.name) == "Draft"


async def test_final_state_checks_hold(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN)
    await grunt.db.set_value("ApPaper", name, "note", None)
    with pytest.raises(ERRORS):
        await desk.press(ANN, name)
    assert await _state(name) == "Review"
    assert await _decisions(name) == []


async def test_settings_changed_meanwhile(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    flow = await grunt.db.get_value("Workflow", {"document_type": "ApPaper"}, "name")
    renamed = [*SEND, APPROVE | {"action": "Agree"}]
    await paper.save_doc("Workflow", flow, {"transitions": renamed})
    clear_cache()
    await desk.press(ANN, name, "Agree")
    assert await _state(name) == "Review"
    await desk.press(BOB, name, "Agree")
    assert await _state(name) == "Published"


async def test_a_comment_without_the_last_approval(paper, desk):
    await _workflow(paper, APPROVE | {"require_comment": True})
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name, __comment="Fine <b>")
    assert (await _decisions(name))[0]["comment"] == "Fine <b>"
    assert await grunt.db.exists("Comment", {"reference_id": name})


# --- the document changes ---------------------------------------------------


async def test_edit_cancels(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await desk.edit(name, title="Plan B")
    assert (await _decisions(name))[0]["cancelled_at"]
    assert await desk.buttons(ANN, name) == {"Approve", "Return"}
    await desk.press(ANN, name)
    await desk.press(BOB, name)
    assert await _state(name) == "Published"


async def test_edit_of_a_row_cancels(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB, lines=[{"what": "pens"}])
    await desk.press(ANN, name)
    row = (await grunt.get_doc("ApPaper", name))["lines"][0]
    await desk.edit(name, lines=[{"name": row["name"], "what": "tanks"}])
    assert (await _decisions(name))[0]["cancelled_at"]


async def test_unchanged_save_keeps(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB, lines=[{"what": "pens"}], amount="10.50")
    await desk.press(ANN, name)
    async with desk.as_(AUTHOR, W):
        same = await grunt.get_doc("ApPaper", name)
        await grunt.save_doc("ApPaper", name, {**dict(same), "amount": 10.5})
        await grunt.new_doc(
            "Comment",
            {"reference_doctype": "ApPaper", "reference_id": name, "content": "hi"},
        )
    assert not (await _decisions(name))[0]["cancelled_at"]


async def test_list_change_keeps_and_gives_access(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await desk.edit(name, approvers=_rows(ANN, BOB, CAT))
    assert not (await _decisions(name))[0]["cancelled_at"]
    assert await desk.buttons(CAT, name) == {"Approve", "Return"}
    await desk.press(BOB, name)
    assert await _state(name) == "Review"


async def test_removed_approver_no_longer_counts(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await desk.edit(name, approvers=_rows(BOB, CAT))
    await desk.press(BOB, name)
    assert await _state(name) == "Review"


async def test_shorter_list_completes(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    result = await desk.edit(name, approvers=_rows(ANN))
    assert await _state(name) == "Published" and result["status"] == "Published"


async def test_list_may_not_name_an_inactive_person(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN)
    await grunt.db.set_value("User", CAT, "is_active", False)
    with pytest.raises(ERRORS):
        await desk.edit(name, approvers=_rows(ANN, CAT))


async def test_system_save_keeps(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await grunt.save_doc("ApPaper", name, {"title": "Import"})
    assert not (await _decisions(name))[0]["cancelled_at"]


async def test_deactivated_approver_is_still_waited_for(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await grunt.db.set_value("User", BOB, "is_active", False)
    await desk.press(ANN, name)
    assert await _state(name) == "Review"
    await desk.edit(name, title="Still editable")
    await desk.edit(name, approvers=_rows(ANN))
    await desk.press(ANN, name)
    assert await _state(name) == "Published"


async def test_rows_go_with_the_document(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    async with desk.as_(AUTHOR, W):
        copy = await grunt.copy_doc("ApPaper", name)
        await grunt.delete_doc("ApPaper", name)
    assert await _decisions(name) == [] and await _decisions(copy["name"]) == []


async def test_two_last_approvals_at_once(paper, desk, engine):
    """Each waits for the other's: nobody's is lost, and the document moves once."""
    if engine.dialect.name == "sqlite":
        pytest.skip("SQLite has one writer")
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.session.commit()

    async def approve(email: str) -> None:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            async with grunt.context(session, engine, _as(email)):
                await grunt.submit("ApPaper", name, "Approve")
            await session.commit()

    await asyncio.gather(approve(ANN), approve(BOB))
    await desk.session.rollback()
    assert await _state(name) == "Published"
    assert len(await _decisions(name)) == 2


# --- what people see --------------------------------------------------------


async def _awaiting(desk: _Desk, email: str, *roles: str) -> list[str]:
    async with desk.as_(email, *roles):
        return [i["name"] for i in await awaiting_actions(email)]


async def test_inbox_only_until_decided(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.sent(CAT)
    assert await _awaiting(desk, ANN) == [name]
    assert name not in await _awaiting(desk, CAT)
    await desk.press(ANN, name)
    assert await _awaiting(desk, ANN) == []
    assert await _awaiting(desk, BOB) == [name]


async def test_inbox_through_a_link(paper, desk):
    await _workflow(paper, APPROVE | {"approvers_field": "boss.dept.head"})
    dept = await paper.new_doc("ApDept", {"head": ANN})
    boss = await paper.new_doc("ApBoss", {"user_id": BOB, "dept": dept.name})
    name = await desk.sent(boss=boss.name)
    assert await _awaiting(desk, ANN) == [name]
    assert await _awaiting(desk, BOB) == []


async def test_inbox_of_role_approvals(paper, desk):
    role_only = {**APPROVE, "approvers_field": None, "approvals_needed": 2, "allowed_roles": E}
    await _workflow(paper, role_only)
    name = await desk.sent()
    await desk.press(EDITOR, name, "Approve", E)
    assert await _awaiting(desk, EDITOR, E) == []
    assert await _awaiting(desk, EDITOR2, E) == [name]


async def test_next_actors_only_waiting(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    doc = dict(await grunt.get_doc("ApPaper", name))
    assert await next_actors("ApPaper", doc) == [ANN, BOB]
    await desk.press(ANN, name)
    assert await next_actors("ApPaper", doc) == [BOB]


async def test_sidebar_section(paper, desk):
    await _workflow(paper)
    async with desk.as_(AUTHOR, W):
        draft = await grunt.new_doc("ApPaper", {"title": "x"})
        assert await approvals.sidebar_rows("ApPaper", draft.name, draft) == []
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await grunt.db.set_value("User", BOB, "is_active", False)
    doc = await grunt.get_doc("ApPaper", name)
    rows = await approvals.sidebar_rows("ApPaper", name, doc)
    assert [r["label"] for r in rows] == ["Approve", "ann T", "bob T"]
    assert rows[0]["value"] == "1 / 2"
    assert rows[1]["indicator"] == "green" and rows[1]["datetime"]
    assert rows[2]["indicator"] == "red"  # no active account
    await desk.edit(name, approvers=_rows(ANN))
    doc = await grunt.get_doc("ApPaper", name)  # published: the last round stays visible
    assert [r["label"] for r in await approvals.sidebar_rows("ApPaper", name, doc)] == ["ann T"]


async def test_on_approval_rule(paper, desk):
    await _workflow(paper)
    for event in ("on_approval", "on_transition"):
        await paper.new_doc(
            "Notification",
            {
                "ref_doctype": "ApPaper",
                "event": event,
                "recipients": [{"kind": "Author"}],
                "channels": [{"channel": "in_app"}],
                "subject_template": event + " {{ action }} {{ cancelled }}",
                "message_template": "{{ approved }}/{{ needed }}",
            },
        )
    name = await desk.sent(ANN, BOB)

    async def told() -> list[str]:
        rows = await grunt.db.get_all(
            "NotificationLog",
            filters={"user": AUTHOR},
            fields=["subject"],
            order_by="created_at",
            order="asc",
        )
        return [r.subject for r in rows if r.subject.startswith("on_")]

    await desk.press(ANN, name)
    assert await told() == ["on_approval Approve False"]
    async with desk.as_(EDITOR, E):
        await grunt.save_doc("ApPaper", name, {"title": "Other"})
    assert await told() == ["on_approval Approve False", "on_approval Approve True"]
    await desk.press(ANN, name)
    await desk.press(BOB, name)
    assert [s.split()[0] for s in await told()] == ["on_approval"] * 3 + ["on_transition"]


async def test_sheet(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(BOB, name, "Return", __comment="<script>x</script>")
    await desk.press(AUTHOR, name, "Send", W)
    await desk.press(ANN, name)
    doc = dict(await grunt.get_doc("ApPaper", name))
    html = await render_print_html("ApPaper", doc, "approval_sheet")
    assert "ann T" in html and "bob T" in html and "<script>x" not in html
    assert "&lt;script&gt;" in html
    async with desk.as_(CAT):
        with pytest.raises(ERRORS):
            await print_document("ApPaper", name, print_format="approval_sheet")


async def test_the_form_knows(paper, desk):
    await _workflow(paper)
    meta = await doctype_registry.get("ApPaper")
    assert (await dump_doctype(meta))["workflow_approvals"] is True
    name = await desk.sent(ANN, BOB)
    async with desk.as_(ANN):
        rows = await workflow_api.get_workflow_transitions("ApPaper", name)
        by_action = {r["action"]: r for r in rows}
        assert by_action["Approve"]["approvals"] == {"needed": 2, "given": 0}
        seen = (await grunt.get_doc("ApPaper", name))["modified_at"]
        done = await workflow_api.apply_workflow_transition(
            "ApPaper", name, "Approve", modified_at=seen
        )
    assert done["__approvals"] == {"needed": 2, "given": 1}


# --- found in review --------------------------------------------------------


async def test_a_stale_form_approves_nothing(paper, desk):
    """The text changed between opening the document and pressing the button."""
    await _workflow(paper)
    name = await desk.sent(ANN)
    async with desk.as_(ANN):
        seen = (await grunt.get_doc("ApPaper", name))["modified_at"]
    await desk.edit(name, title="Other text")
    async with desk.as_(ANN):
        for stale in (seen, None):
            with pytest.raises(ERRORS) as exc:
                await workflow_api.apply_workflow_transition(
                    "ApPaper", name, "Approve", modified_at=stale
                )
            assert exc.value.status_code == 409
        now = (await grunt.get_doc("ApPaper", name))["modified_at"]
        await workflow_api.apply_workflow_transition("ApPaper", name, "Approve", modified_at=now)
    assert await _state(name) == "Published"


async def test_retention_leaves_decisions(paper):
    meta = await doctype_registry.get("WorkflowApproval")
    assert not meta.is_log and not meta.retention_days


async def test_rename_takes_the_decisions_along(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await paper.rename_doc("ApPaper", name, "moved")
    assert [r["user"] for r in await _decisions("moved")] == [ANN]
    assert await _decisions(name) == []
    # A document of the old name starts clean, and its approvals can be stored.
    async with desk.as_(AUTHOR, W):
        other = await grunt.new_doc("ApPaper", {"title": "o", "approvers": _rows(ANN, BOB)})
        await grunt.submit("ApPaper", other.name, "Send")
    await paper.rename_doc("ApPaper", other.name, name)
    await desk.press(ANN, name)
    assert await _state(name) == "Review"
    await desk.press(BOB, "moved")  # the share moved too
    assert await _state("moved") == "Published"


async def _reader_role(paper: Any, *users: str, **scope: Any) -> None:
    for user in users:
        doc = await paper.get_doc("User", user)
        rows = [*(doc.get("roles") or []), {"role_name": "ApReader", **scope}]
        await paper.save_doc("User", user, {"roles": rows})


async def _with_reader(paper: Any) -> None:
    await paper.new_doc("Role", {"role_name": "ApReader"})
    meta = await paper.get_doc("DocType", "ApPaper")
    rows = [*meta["permissions"], {"role": "ApReader", "actions": ["read"]}]
    await paper.save_doc("DocType", "ApPaper", {"permissions": rows})
    clear_cache()


BY_READERS = {
    **APPROVE,
    "approvers_field": None,
    "approvals_needed": 2,
    "allowed_roles": "ApReader",
}


async def test_role_holders_without_write_can_finish(paper, desk):
    await _with_reader(paper)
    await _reader_role(paper, ANN, BOB)
    await _workflow(paper, BY_READERS)
    name = await desk.sent()
    await desk.press(ANN, name, "Approve", "ApReader")
    await desk.press(BOB, name, "Approve", "ApReader")
    assert await _state(name) == "Published"


async def test_a_role_approves_only_within_its_scope(paper, desk):
    await _with_reader(paper)
    mine = await paper.new_doc("ApBoss", {"user_id": ANN})
    other = await paper.new_doc("ApBoss", {"user_id": BOB})
    scope = {"scope_doctype": "ApBoss", "scope_value": mine.name}
    await _reader_role(paper, ANN, **scope)
    await _workflow(paper, BY_READERS)
    foreign = await desk.sent(boss=other.name)
    within = await desk.sent(boss=mine.name)
    transition = _t(**BY_READERS | {"allowed_roles": "ApReader"})
    for name, allowed in ((foreign, False), (within, True)):
        doc = await grunt.get_doc("ApPaper", name)
        assert await approvals.holds_role("ApPaper", dict(doc), transition, ANN) is allowed
    # Reading it through another role does not help.
    roles: list[Any] = ["ApWriter", {"role_name": "ApReader", **scope}]
    async with grunt.context(desk.session, desk.engine, _as(ANN, *roles)):
        with pytest.raises(ERRORS):
            await grunt.submit("ApPaper", foreign, "Approve")
    assert await _decisions(foreign) == []


async def test_created_in_a_collecting_state(paper, desk):
    clear_cache()
    await paper.new_doc(
        "Workflow",
        {
            "document_type": "ApPaper",
            "workflow_state_field": "status",
            "states": [{"state": "Review", "is_initial": True}, {"state": "Published"}],
            "transitions": [APPROVE],
        },
    )
    async with desk.as_(AUTHOR, W):
        with pytest.raises(ERRORS):
            await grunt.new_doc("ApPaper", {"title": "x"})
        doc = await grunt.new_doc("ApPaper", {"title": "x", "approvers": _rows(ANN)})
    await desk.press(ANN, doc.name)
    assert await _state(doc.name) == "Published"


async def test_the_last_approver_may_lose_sight_of_the_document(paper, desk):
    await paper.new_doc("Role", {"role_name": "ApReader"})
    meta = await paper.get_doc("DocType", "ApPaper")
    only_review = {"role": "ApReader", "actions": ["read"], "match": "status == 'Review'"}
    await paper.save_doc("DocType", "ApPaper", {"permissions": [*meta["permissions"], only_review]})
    clear_cache()
    await _reader_role(paper, ANN)
    await _workflow(paper)
    name = await desk.sent(ANN)
    await desk.press(ANN, name, "Approve", "ApReader")
    assert await _state(name) == "Published"
    async with desk.as_(ANN, "ApReader"):
        assert (await grunt.get_doc("ApPaper", name)).title == "Plan"


async def test_refusal_is_declared_not_guessed(paper, desk):
    one = {"approvals_needed": 1}
    await _workflow(paper, APPROVE | one, RETURN, APPROVE | one | {"action": "Director"})
    name = await desk.sent(ANN, BOB)
    assert await _awaiting(desk, ANN) == [name]
    await desk.press(ANN, name, "Return", __comment="no")
    await desk.press(AUTHOR, name, "Send", W)
    await desk.press(BOB, name, "Director")
    assert [r["decision"] for r in await _decisions(name)] == ["Rejected", "Approved"]


async def test_a_shorter_list_keeps_to_the_condition(paper, desk):
    await _workflow(paper, APPROVE | {"condition": "doc['amount'] > 0"})
    name = await desk.sent(ANN, BOB, amount=5)
    await desk.press(ANN, name)
    await grunt.db.set_value("ApPaper", name, "amount", 0)
    await desk.edit(name, approvers=_rows(ANN))
    assert await _state(name) == "Review"


async def test_the_list_is_checked_as_stored(paper, desk):
    """After the controller's hooks: one may fill the list in or empty it."""
    wanted: list[Any] = [_rows(ANN)]

    class Filling(Document):
        async def before_save(self) -> None:
            if (t := current_transition()) and t.action == "Send":
                self.data["approvers"] = wanted[0]

    document_registry.register("ApPaper", Filling)
    try:
        await _workflow(paper)
        name = await desk.sent()
        assert await _awaiting(desk, ANN) == [name]  # stored, not only checked
        wanted[0] = []
        with pytest.raises(ERRORS):
            await desk.sent(ANN)
    finally:
        document_registry._forget("ApPaper")
    async with desk.as_(AUTHOR, W):
        with pytest.raises(ERRORS):
            await grunt.save_doc("ApPaper", name, {"approvers": []}, ignore_permissions=True)


async def test_what_counts_as_a_change(paper):
    meta = await doctype_registry.get_meta("ApPaper")
    lines = [{"name": "1", "idx": 0, "what": "a"}, {"name": "2", "idx": 1, "what": "b"}]
    for before, after, changed in (
        ({"title": "a"}, {"title": "b"}, {"title"}),
        ({"lines": [{"name": "1", "what": "a"}]}, {"lines": [{"name": "2", "what": "a"}]}, set()),
        ({"lines": [{"what": "a"}]}, {"lines": [{"what": "b"}]}, {"lines"}),
        ({"lines": lines}, {"lines": lines[:1]}, {"lines"}),
        ({"lines": lines}, {"lines": lines[::-1]}, {"lines"}),
        ({"lines": [{"what": "a", "doctype": "ApLine"}]}, {"lines": [{"what": "a"}]}, set()),
        ({"amount": "10.50"}, {"amount": 10.5}, set()),
        ({"title": "a"}, {}, set()),
        ({"data": {"on": False}}, {"data": {"on": None}}, {"data"}),
        ({"data": {"a": 1, "b": 2}}, {"data": '{"b": 2, "a": 1}'}, set()),
        ({"title": "2027-01-02 12:00:00"}, {"title": "2027-01-02T12:00:00+00:00"}, {"title"}),
        ({"title": "007"}, {"title": "7"}, {"title"}),
        ({"at": "2027-01-02 12:00:00"}, {"at": "2027-01-02T12:00:00+00:00"}, set()),
        # Not fields of the DocType: system columns and what a read adds.
        ({"modified_by": "a", "idx": 1}, {"modified_by": "b", "idx": 2}, set()),
        ({"_seen": [], "extra": 1}, {"_seen": ["a"], "extra": 2}, set()),
    ):
        assert await approvals.changed_content(meta, before, after) == changed


async def test_a_declared_field_counts_whatever_its_name(paper):
    """``DocTypeLink`` has a field of its own named like a system column."""
    meta = await doctype_registry.get_meta("DocTypeLink")
    before, after = {"parent_doctype": "User"}, {"parent_doctype": "Role"}
    assert await approvals.changed_content(meta, before, after) == {"parent_doctype"}


async def test_same_state_cannot_collect(paper):
    with pytest.raises(ERRORS):
        await _workflow(paper, APPROVE | {"to_state": "Review"})


async def test_inbox_cost_does_not_grow(paper, desk, engine):
    from sqlalchemy import event

    await _workflow(paper)
    for _n in range(2):
        await desk.sent(ANN, BOB)
    counted: list[int] = [0]

    def count(*args: Any) -> None:
        counted[0] += 1

    async def cost() -> int:
        await _awaiting(desk, ANN)
        counted[0] = 0
        assert await _awaiting(desk, ANN)
        return counted[0]

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    try:
        few = await cost()
        for _n in range(6):
            await desk.sent(ANN, BOB)
        many = await cost()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count)
    assert many - few <= 12  # titles and read checks; not a document each


async def test_an_edit_that_enters_the_state(paper, desk):
    """An ``on_edit`` transition into a collecting state is checked like a button."""
    edited = {
        "from_state": "Published",
        "to_state": "Review",
        "action": "Edited",
        "on_edit": True,
        "allowed_roles": W,
    }
    await _workflow(paper, APPROVE, RETURN, edited)
    name = await desk.sent(ANN)
    await desk.press(ANN, name)
    with pytest.raises(ERRORS):
        await desk.edit(name, title="New", approvers=[])
    await desk.edit(name, title="New", approvers=_rows(BOB))
    assert await _state(name) == "Review"
    assert await _awaiting(desk, BOB) == [name]
    await desk.press(BOB, name)
    assert [r["user"] for r in await _decisions(name)] == [ANN, BOB]
    assert await _state(name) == "Published"


async def test_restored_from_the_trash(paper, desk):
    """The decisions went with the document: everyone is asked again."""
    from grunt.activity.doctypes.DeletedDocument.deleted_document import restore

    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    await paper.delete_doc("ApPaper", name)
    assert await _decisions(name) == []
    kept = await grunt.db.get_value("DeletedDocument", {"deleted_name": name}, "name")
    await restore(kept)
    assert await _state(name) == "Review"
    assert await _awaiting(desk, ANN) == [name]


async def test_rejection_by_role(paper, desk):
    """A role's refusal is on the sheet too, and needs one person."""
    by_role = {"approvers_field": None, "allowed_roles": E, "approvals_needed": 0}
    await _workflow(paper, APPROVE, RETURN | by_role)
    name = await desk.sent(ANN)
    await desk.press(EDITOR, name, "Return", E, __comment="no")
    assert await _state(name) == "Rework"
    assert [(r["user"], r["decision"]) for r in await _decisions(name)] == [(EDITOR, "Rejected")]


@pytest.mark.parametrize(
    "bad",
    [
        {"is_rejection": True, "approvals_needed": 2},
        {"approvers_field": None, "approvals_needed": 2},
    ],
)
async def test_workflow_refuses_unclear_deciders(paper, bad):
    with pytest.raises(ERRORS):
        await _workflow(paper, APPROVE | bad)


# --- found by CodeRabbit ----------------------------------------------------


async def test_other_columns_of_the_approvers_table_are_content(paper, desk):
    await _workflow(paper, APPROVE | {"approvers_field": "lines.who"})
    lines = [{"who": ANN, "what": "pens"}, {"who": BOB, "what": "ink"}]
    name = await desk.sent(lines=lines)
    await desk.press(ANN, name)
    # The same people, another text - and the one left unasked taken off.
    await desk.edit(name, lines=[{"who": ANN, "what": "tanks"}])
    assert await _state(name) == "Review"
    assert all(r["cancelled_at"] for r in await _decisions(name))


async def test_approvers_computed_by_a_formula(paper, desk):
    await _workflow(paper, APPROVE | {"approvers_field": "reviewer"})
    name = await desk.sent()
    await desk.press(ANN, name)
    assert await _state(name) == "Published"


async def test_cancellation_names_the_cancelled_action(paper, desk):
    await _workflow(paper, RETURN, APPROVE)
    await paper.new_doc(
        "Notification",
        {
            "ref_doctype": "ApPaper",
            "event": "on_approval",
            "recipients": [{"kind": "Author"}],
            "channels": [{"channel": "in_app"}],
            "subject_template": "on_approval {{ action }} {{ cancelled }}",
            "message_template": "x",
        },
    )
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    async with desk.as_(EDITOR, E):
        await grunt.save_doc("ApPaper", name, {"title": "Other"})
    told = await grunt.db.get_all("NotificationLog", filters={"user": AUTHOR}, pluck="subject")
    assert sorted(s for s in told if s.startswith("on_")) == [
        "on_approval Approve False",
        "on_approval Approve True",
    ]


async def test_someone_else_moved_it_first(paper, desk):
    await _workflow(paper, APPROVE | {"approvals_needed": 1})
    name = await desk.sent(ANN, BOB)
    async with desk.as_(BOB):
        seen = (await grunt.get_doc("ApPaper", name))["modified_at"]
    await desk.press(ANN, name)
    async with desk.as_(BOB):
        with pytest.raises(ERRORS) as exc:
            await workflow_api.apply_workflow_transition(
                "ApPaper", name, "Approve", modified_at=seen
            )
    assert exc.value.status_code == 409


async def test_a_new_linked_approver_is_told_once_they_can_read(paper, desk):
    boss = await paper.new_doc("ApBoss", {"user_id": ANN})
    await _workflow(paper, APPROVE | {"approvers_field": "boss.user_id"})
    name = await desk.sent(boss=boss.name)
    doc = dict(await grunt.get_doc("ApPaper", name))
    assert await next_actors("ApPaper", doc) == [ANN]
    await paper.save_doc("ApBoss", boss.name, {"user_id": BOB})
    assert await next_actors("ApPaper", doc) == []
    await desk.edit(name, title="Plan 2")
    assert await next_actors("ApPaper", doc) == [BOB]


async def test_renamed_account_keeps_unique_keys(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    before = await grunt.db.get_value("WorkflowApproval", {"doc_id": name}, "dedup_key")
    await paper.rename_doc("User", ANN, "ann-new")
    row = await grunt.db.get_value(
        "WorkflowApproval", {"doc_id": name}, ["user", "doc_id", "dedup_key"], as_dict=True
    )
    assert row and (row["user"], row["doc_id"]) == ("ann-new", name) and row["dedup_key"] != before


async def test_decided_documents_do_not_hide_older_ones(paper, desk, monkeypatch):
    role_only = {**APPROVE, "approvers_field": None, "approvals_needed": 2, "allowed_roles": E}
    await _workflow(paper, role_only)
    old, new = await desk.sent(), await desk.sent()
    await desk.press(EDITOR, new, "Approve", E)
    monkeypatch.setattr("grunt.workflow.inbox._PER_DOCTYPE", 1)
    assert await _awaiting(desk, EDITOR, E) == [old]


async def test_inbox_offers_a_named_refusal_beside_a_role_approval(paper, desk):
    by_role = {"approvers_field": None, "approvals_needed": 2, "allowed_roles": E}
    await _workflow(paper, APPROVE | by_role, RETURN)
    await desk.sent(EDITOR)
    async with desk.as_(EDITOR, E):
        (item,) = await awaiting_actions(EDITOR)
    assert sorted(item["actions"]) == ["Approve", "Return"]


async def test_sheet_names_the_state_and_speaks_the_language(paper, desk):
    await _workflow(paper)
    name = await desk.sent(ANN, BOB)
    await desk.press(ANN, name)
    html = await render_print_html(
        "ApPaper", dict(await grunt.get_doc("ApPaper", name)), "approval_sheet"
    )
    assert ">Review<" in html and ">Approve<" in html
    assert f'lang="{translation_service.get_lang()}"' in html


async def test_rejection_flag_reads_back(paper):
    await _workflow(paper)
    flow_name = await grunt.db.get_value("Workflow", {"document_type": "ApPaper"}, "name")
    flow = await grunt.get_doc("Workflow", flow_name)
    flags = {t.action: bool(t.is_rejection) for t in flow.transitions}
    assert flags["Return"] and not flags["Approve"]
