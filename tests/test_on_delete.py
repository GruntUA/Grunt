"""``DocField.on_delete``: what happens to a link when its target is deleted (#360)."""

from contextlib import contextmanager

import pytest
from fastapi import HTTPException

pytestmark = pytest.mark.asyncio


def _dt(name: str, *fields: dict, **extra) -> dict:
    return {"name": name, "label": name, "module": "core", "fields": list(fields), **extra}


def _f(fieldname: str, fieldtype: str = "Data", **extra) -> dict:
    return {"fieldname": fieldname, "label": fieldname, "fieldtype": fieldtype, **extra}


async def _save(*doctypes: dict) -> None:
    from grunt.api.v1.meta import save_doctype

    for data in doctypes:
        await save_doctype(doctype_data={**data, "__is_new": True})


# The property


@pytest.mark.parametrize(
    "field",
    [
        _f("ref", "Link", options="OdTarget", required=True, on_delete="clear"),
        _f("ref", "MultiLink", options="OdTarget", on_delete="cascade"),
        _f("ref", "Data", on_delete="restrict"),
        _f("ref", "Link", options="OdTarget", is_virtual=True, on_delete="restrict"),
    ],
)
async def test_a_policy_the_field_cannot_follow_is_refused(ctx, field):
    with pytest.raises(HTTPException) as exc:
        await _save(_dt("OdBad", field))
    assert exc.value.status_code == 422


async def test_ask_is_allowed_on_a_required_link(ctx):
    await _save(
        _dt("OdTarget", _f("title")),
        _dt("OdGood", _f("ref", "Link", options="OdTarget", required=True, on_delete="ask")),
    )


# One document


PERMS = [
    {"role": "System Manager", "actions": ["read", "write", "create", "delete"]},
    {"role": "Od Clerk", "actions": ["read", "write", "create", "delete"]},
]
READ_ONLY = [PERMS[0], {"role": "Od Clerk", "actions": ["read"]}]


def _link(policy: str | None, fieldname: str = "ref", **extra) -> dict:
    return _f(fieldname, "Link", options="OdTarget", on_delete=policy, **extra)


@pytest.fixture
async def od(ctx):
    """One source DocType per policy, all linking to ``OdTarget``."""
    await _save(
        _dt("OdTarget", _f("title"), permissions=PERMS),
        _dt("OdKeep", _link(None)),
        _dt("OdRestrict", _link("restrict")),
        _dt("OdClear", _link("clear"), track_changes=True),
        _dt("OdCascade", _f("title"), _link("cascade"), permissions=READ_ONLY),
        _dt("OdAsk", _link("ask")),
        _dt("OdAskRequired", _link("ask", required=True)),
        _dt("OdMulti", _f("refs", "MultiLink", options="OdTarget", on_delete="clear")),
        _dt("OdRow", _link("cascade"), is_child=True),
        _dt("OdRowRestrict", _link("restrict"), is_child=True),
        _dt(
            "OdParent",
            _link("cascade"),
            _f("rows", "Table", options="OdRow"),
            _f("locked", "Table", options="OdRowRestrict"),
        ),
        # Links to a cascade dependent: the second level.
        _dt("OdDeep", _f("up", "Link", options="OdCascade", on_delete="restrict")),
        _dt("OdTree", _f("parent_od", "Link", options="OdTree", on_delete="cascade")),
    )
    await _commit(ctx)


async def _commit(ctx) -> None:
    await ctx.db._session().commit()


async def _new(ctx, doctype: str, **data) -> str:
    return (await ctx.new_doc(doctype, data))["name"]


async def _exists(ctx, doctype: str, name: str) -> bool:
    return bool(await ctx.db.exists(doctype, name))


async def _refused(ctx, name: str, status: int = 409, **kwargs) -> str:
    """The delete of an OdTarget is refused with *status*; its message."""
    with pytest.raises(HTTPException) as exc:
        await ctx.delete_doc("OdTarget", name, **kwargs)
    assert exc.value.status_code == status
    assert await _exists(ctx, "OdTarget", name)
    return str(exc.value.detail)


async def test_empty_policy_keeps_the_link(ctx, od):
    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdKeep", ref=target)
    await ctx.delete_doc("OdTarget", target)
    assert (await ctx.get_doc("OdKeep", src))["ref"] == target


async def test_restrict_refuses_and_names_the_doctype_and_count(ctx, od):
    target = await _new(ctx, "OdTarget")
    for _ in range(2):
        await _new(ctx, "OdRestrict", ref=target)
    message = await _refused(ctx, target)
    assert "OdRestrict" in message
    assert ": 2" in message


async def test_clear_empties_the_field_and_leaves_a_version(ctx, od):
    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdClear", ref=target)
    await ctx.delete_doc("OdTarget", target)
    assert not (await ctx.get_doc("OdClear", src))["ref"]
    versions = await ctx.db.get_all(
        "DocVersion", filters={"ref_doctype": "OdClear", "doc_id": src}, fields=["name"]
    )
    assert len(versions) == 1


async def test_clear_removes_only_the_matching_multilink_entry(ctx, od):
    a, b = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdMulti", refs=[a, b])
    await ctx.delete_doc("OdTarget", a)
    assert (await ctx.get_doc("OdMulti", src))["refs"] == [b]


async def test_cascade_deletes_dependents_through_their_hooks_and_trash(ctx, od):
    from grunt import hooks

    seen: list[str] = []

    async def capture(event: str, doc: dict, **_kw) -> None:
        seen.append(str(doc["name"]))

    hooks.on_doc("OdCascade", "after_delete")(capture)
    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdCascade", ref=target)
    try:
        await ctx.delete_doc("OdTarget", target)
    finally:
        handlers = hooks.DOC_EVENT_REGISTRY["OdCascade"]
        handlers["after_delete"] = [
            h for h in handlers["after_delete"] if h["handler"] is not capture
        ]
    assert not await _exists(ctx, "OdCascade", src)
    assert seen == [src]
    assert await ctx.db.count("DeletedDocument", {"deleted_name": src}) == 1


async def test_cascade_in_a_child_table_removes_the_row_only(ctx, od):
    a, b = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdParent", rows=[{"ref": a}, {"ref": b}])
    await ctx.delete_doc("OdTarget", a)
    assert [r["ref"] for r in (await ctx.get_doc("OdParent", src))["rows"]] == [b]


async def test_restrict_two_levels_down_changes_nothing(ctx, od):
    target = await _new(ctx, "OdTarget")
    middle = await _new(ctx, "OdCascade", ref=target)
    await _new(ctx, "OdDeep", up=middle)
    cleared = await _new(ctx, "OdClear", ref=target)
    assert "OdDeep" in await _refused(ctx, target)
    assert await _exists(ctx, "OdCascade", middle)
    assert (await ctx.get_doc("OdClear", cleared))["ref"] == target


async def test_cycle_and_self_link_end(ctx, od):
    a = await _new(ctx, "OdTree")
    b = await _new(ctx, "OdTree", parent_od=a)
    await ctx.save_doc("OdTree", a, {"parent_od": b})
    own = await _new(ctx, "OdTree")
    await ctx.save_doc("OdTree", own, {"parent_od": own})
    await ctx.delete_doc("OdTree", a)
    await ctx.delete_doc("OdTree", own)
    assert await ctx.db.count("OdTree", {}) == 0


async def test_child_row_of_a_document_being_deleted_does_not_block(ctx, od):
    target = await _new(ctx, "OdTarget")
    parent = await _new(ctx, "OdParent", ref=target, locked=[{"ref": target}])
    await ctx.delete_doc("OdTarget", target)
    assert not await _exists(ctx, "OdParent", parent)


async def test_cascade_without_delete_permission_is_refused(ctx, od):
    from tests.support import acting_as, make_user

    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdCascade", ref=target)
    cleared = await _new(ctx, "OdClear", ref=target)
    clerk = make_user("clerk@example.com", ["Od Clerk"])
    with acting_as(clerk), pytest.raises(HTTPException) as exc:
        await ctx.delete_doc("OdTarget", target)
    assert exc.value.status_code == 403
    assert await _exists(ctx, "OdTarget", target)
    assert await _exists(ctx, "OdCascade", src)
    assert (await ctx.get_doc("OdClear", cleared))["ref"] == target


async def test_ask_without_a_choice_is_refused(ctx, od):
    target = await _new(ctx, "OdTarget")
    await _new(ctx, "OdAsk", ref=target)
    assert "OdAsk" in await _refused(ctx, target)


@pytest.mark.parametrize("choice", ["clear", "cascade", "keep"])
async def test_ask_applies_the_choice(ctx, od, choice):
    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdAsk", ref=target)
    await ctx.delete_doc("OdTarget", target, link_actions={"OdAsk.ref": choice})
    assert not await _exists(ctx, "OdTarget", target)
    assert await _exists(ctx, "OdAsk", src) is (choice != "cascade")
    if choice != "cascade":
        kept = target if choice == "keep" else None
        assert (await ctx.get_doc("OdAsk", src))["ref"] == kept


async def test_choice_cannot_override_restrict(ctx, od):
    target = await _new(ctx, "OdTarget")
    await _new(ctx, "OdRestrict", ref=target)
    await _refused(ctx, target, link_actions={"OdRestrict.ref": "cascade"})


async def test_clear_choice_on_a_required_field_is_refused(ctx, od):
    target = await _new(ctx, "OdTarget")
    await _new(ctx, "OdAskRequired", ref=target)
    await _refused(ctx, target, 400, link_actions={"OdAskRequired.ref": "clear"})


async def test_replace_with_wins_over_restrict(ctx, od):
    a, b = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdRestrict", ref=a)
    await ctx.delete_doc("OdTarget", a, b)
    assert (await ctx.get_doc("OdRestrict", src))["ref"] == b


# Many documents


async def test_bulk_documents_linking_each_other_are_deleted_together(ctx, od):
    target = await _new(ctx, "OdTarget")
    middle = await _new(ctx, "OdCascade", ref=target)
    a = await _new(ctx, "OdTree")
    b = await _new(ctx, "OdTree", parent_od=a)
    assert await ctx.bulk_delete_docs("OdTree", [a, b]) == (2, [])
    assert await ctx.bulk_delete_docs("OdTarget", [target]) == (1, [])
    assert not await _exists(ctx, "OdCascade", middle)


async def test_bulk_reports_the_restricted_one_and_deletes_the_rest(ctx, od):
    a, b = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    await _new(ctx, "OdRestrict", ref=a)
    deleted, errors = await ctx.bulk_delete_docs("OdTarget", [a, b])
    assert deleted == 1
    assert len(errors) == 1
    assert errors[0].startswith(f"{a}: ")
    assert "OdRestrict" in errors[0]
    assert await _exists(ctx, "OdTarget", a)


@contextmanager
def _signed(*names: str):
    """A write guard that refuses any change of *names*. Guards don't stop the
    system user the tests run as, so the block runs as an administrator."""
    from grunt.document.guards import _GUARDS, register_write_guard
    from grunt.errors import throw
    from tests.support import acting_as, make_user

    def guard(action, doctype, existing, changes, user):
        if existing["name"] in names:
            throw("signed")

    register_write_guard(guard)
    try:
        with acting_as(make_user("admin@example.com", is_superadmin=True)):
            yield
    finally:
        _GUARDS.remove(guard)


async def test_bulk_refused_document_still_protects_its_target(ctx, od):
    """The unrelated document goes, whatever the order."""
    peer = _f("peer", "Link", options="OdPeer", on_delete="restrict")
    await _save(_dt("OdPeer", peer, permissions=PERMS))
    b = await _new(ctx, "OdPeer")
    a = await _new(ctx, "OdPeer", peer=b)
    c = await _new(ctx, "OdPeer")
    with _signed(a):
        deleted, errors = await ctx.bulk_delete_docs("OdPeer", [b, a, c])
    assert deleted == 1
    assert [e.split(":")[0] for e in errors] == [b, a]
    assert [await _exists(ctx, "OdPeer", n) for n in (a, b, c)] == [True, True, False]


async def test_bulk_refused_document_protects_what_the_cascade_reaches(ctx, od):
    """B is refused and needs X, which the cascade of A would delete."""
    await _save(
        _dt(
            "OdHead",
            _f("x", "Link", options="OdMid", on_delete="restrict"),
            permissions=PERMS,
        ),
        _dt("OdMid", _f("a", "Link", options="OdHead", on_delete="cascade"), permissions=PERMS),
    )
    a = await _new(ctx, "OdHead")
    x = await _new(ctx, "OdMid", a=a)
    b = await _new(ctx, "OdHead", x=x)
    with _signed(b):
        deleted, errors = await ctx.bulk_delete_docs("OdHead", [a, b])
    assert (deleted, len(errors)) == (0, 2)
    assert await _exists(ctx, "OdHead", a)
    assert await _exists(ctx, "OdMid", x)


async def test_bulk_passes_choices(ctx, od):
    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdAsk", ref=target)
    result = await ctx.bulk_delete_docs("OdTarget", [target], link_actions={"OdAsk.ref": "clear"})
    assert result == (1, [])
    assert not (await ctx.get_doc("OdAsk", src))["ref"]


async def test_fast_delete_is_refused_when_a_rule_points_here(ctx, od, db_session, monkeypatch):
    from contextlib import asynccontextmanager

    from grunt.auth.doctypes.User.user import SYSTEM_USER
    from grunt.document import bulk_ops
    from grunt.local import require_engine

    sent: list[dict] = []

    class Manager:
        async def send_to_user(self, user, message):
            sent.append(message)

    @asynccontextmanager
    async def _session():
        yield db_session

    target = await _new(ctx, "OdTarget")
    await _commit(ctx)
    monkeypatch.setattr(bulk_ops, "async_session_factory", _session)
    task = bulk_ops.BulkDeleteTask()
    monkeypatch.setattr(task, "_manager", Manager())
    await task.run_fast_delete_all(
        "OdTarget", filters=None, user=SYSTEM_USER.name, engine=require_engine()
    )
    assert sent[-1]["event"] == "bulk_delete_done"
    assert sent[-1]["data"]["deleted"] == 0
    assert "OdRestrict" in sent[-1]["data"]["errors"][0]
    assert await _exists(ctx, "OdTarget", target)


async def test_rest_delete_takes_link_actions(ctx, od, client, auth_headers):
    import json

    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdAsk", ref=target)
    await _commit(ctx)
    url = f"/api/v1/docs/OdTarget/{target}"

    bad = await client.delete(url, params={"link_actions": "[1]"}, headers=auth_headers)
    assert bad.status_code == 400
    none = await client.delete(url, headers=auth_headers)
    assert none.status_code == 409
    choice = {"link_actions": json.dumps({"OdAsk.ref": "clear"})}
    done = await client.delete(url, params=choice, headers=auth_headers)
    assert done.status_code == 204
    assert not (await ctx.get_doc("OdAsk", src))["ref"]


async def test_rpc_delete_takes_link_actions(ctx, od, client, auth_headers):
    import json

    target = await _new(ctx, "OdTarget")
    await _new(ctx, "OdAsk", ref=target)
    await _commit(ctx)
    r = await client.delete(
        "/api/v1/method/grunt.api.v1.documents.delete_doc",
        params={
            "doctype": "OdTarget",
            "name": target,
            "link_actions": json.dumps({"OdAsk.ref": "keep"}),
        },
        headers=auth_headers,
    )
    assert r.status_code == 200, r.text
    assert not await _exists(ctx, "OdTarget", target)


async def test_veto_in_before_delete_leaves_the_links_alone(ctx, od):
    """Even for a script that catches the refusal and goes on."""
    from grunt.document.registry import document_registry
    from grunt.errors import throw

    async def veto(self) -> None:
        throw("no")

    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, "OdClear", ref=target)
    base = document_registry.get("OdTarget")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(base, "before_delete", veto)
        with pytest.raises(HTTPException):
            await ctx.delete_doc("OdTarget", target)
    assert (await ctx.get_doc("OdClear", src))["ref"] == target


async def test_removed_row_updates_the_total_and_formulas(ctx, od):
    await _save(
        _dt("OdLine", _link("cascade"), _f("amount", "Float"), is_child=True),
        _dt(
            "OdBill",
            _f("rows", "Table", options="OdLine"),
            _f(
                "total",
                "Float",
                aggregate_function="sum",
                aggregate_table="rows",
                aggregate_field="amount",
            ),
            _f("double", "Float", formula="(total or 0) * 2"),
        ),
    )
    a, b = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    bill = await _new(ctx, "OdBill", rows=[{"ref": a, "amount": 10}, {"ref": b, "amount": 5}])
    await ctx.delete_doc("OdTarget", a)
    doc = await ctx.get_doc("OdBill", bill)
    assert (doc["total"], doc["double"]) == (5, 10)


@pytest.mark.parametrize(
    ("doctype", "data"),
    [
        ("OdClear", lambda t: {"ref": t}),
        ("OdMulti", lambda t: {"refs": [t]}),
        ("OdParent", lambda t: {"rows": [{"ref": t}]}),
    ],
)
async def test_a_write_guard_keeps_its_document_unchanged(ctx, od, doctype, data):
    """A signed document is not changed behind the signature's back."""
    target = await _new(ctx, "OdTarget")
    src = await _new(ctx, doctype, **data(target))
    with _signed(src), pytest.raises(HTTPException, match="signed"):
        await ctx.delete_doc("OdTarget", target)
    assert await _exists(ctx, "OdTarget", target)
    doc = await ctx.get_doc(doctype, src)
    assert target in str({k: doc.get(k) for k in ("ref", "refs", "rows")})


async def test_guard_sees_the_change(ctx, od):
    """What esign compares: the stored document and the values to come."""
    from grunt.document.guards import _GUARDS, register_write_guard
    from tests.support import acting_as, make_user

    seen: list[tuple[str, dict]] = []

    def guard(action, doctype, existing, changes, user):
        if action == "update":
            seen.append((doctype, changes))

    a, b = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    await _new(ctx, "OdMulti", refs=[a, b])
    await _new(ctx, "OdParent", rows=[{"ref": a}, {"ref": b}])
    register_write_guard(guard)
    try:
        with acting_as(make_user("admin@example.com", is_superadmin=True)):
            await ctx.delete_doc("OdTarget", a)
    finally:
        _GUARDS.remove(guard)
    changes = dict(seen)
    assert changes["OdMulti"] == {"refs": [b]}
    assert [r["ref"] for r in changes["OdParent"]["rows"]] == [b]


async def test_dependent_deleted_by_a_hook_is_skipped(ctx, od):
    """X and Y go with T; X's own hook has deleted Y by then."""
    from grunt import db
    from grunt.document.registry import document_registry

    await _save(
        _dt("OdX", _link("cascade")),
        _dt("OdY", _link("cascade"), _f("x", "Link", options="OdX")),
    )
    target = await _new(ctx, "OdTarget")
    x = await _new(ctx, "OdX", ref=target)
    y = await _new(ctx, "OdY", ref=target, x=x)

    async def clean_up(self) -> None:
        if self.doctype not in ("OdX", "OdY"):  # one controller class for all
            return
        other = "OdY" if self.doctype == "OdX" else "OdX"
        for name in await db.get_all(other, filters={"ref": target}, pluck="name"):
            await db.delete(other, {"name": name})

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(document_registry.get("OdX"), "before_delete", clean_up)
        await ctx.delete_doc("OdTarget", target)
    assert not await _exists(ctx, "OdX", x)
    assert not await _exists(ctx, "OdY", y)


async def test_an_empty_rule_is_no_rule():
    from grunt.metadata.field import DocField

    field = DocField.model_validate({"fieldname": "ref", "fieldtype": "Link", "on_delete": ""})
    assert field.on_delete is None


# What the dialog shows


async def _impact(doctype: str, name: str, **actions: str) -> dict:
    from grunt.api.v1.document.meta import get_delete_impact

    choices = {key.replace("__", "."): value for key, value in actions.items()}
    return await get_delete_impact(doctype, doc_ids=[name], link_actions=choices)


async def test_impact_reports_the_policy_of_each_group(ctx, od):
    target = await _new(ctx, "OdTarget")
    for source in ("OdKeep", "OdRestrict", "OdClear", "OdCascade", "OdAsk", "OdAskRequired"):
        await _new(ctx, source, ref=target)
    await _new(ctx, "OdMulti", refs=[target])
    impact = await _impact("OdTarget", target)
    assert {g["key"]: g["policy"] for g in impact["groups"]} == {
        "OdKeep.ref": "keep",
        "OdRestrict.ref": "restrict",
        "OdClear.ref": "clear",
        "OdCascade.ref": "cascade",
        "OdAsk.ref": "ask",
        "OdAskRequired.ref": "ask",
        "OdMulti.refs": "clear",
    }
    choices = {g["key"]: g["choices"] for g in impact["groups"]}
    assert choices["OdAsk.ref"] == ["clear", "cascade", "keep"]
    assert choices["OdAskRequired.ref"] == ["cascade", "keep"]
    assert choices["OdKeep.ref"] == []
    assert impact["blocked"] is True
    assert impact["total"] == 7


async def test_impact_follows_the_chosen_cascade(ctx, od):
    await _save(
        _dt("OdLeaf", _f("up", "Link", options="OdAsk", on_delete="restrict")),
        _dt("OdLoose", _f("up", "Link", options="OdAsk")),
    )
    target = await _new(ctx, "OdTarget")
    middle = await _new(ctx, "OdAsk", ref=target)
    await _new(ctx, "OdLeaf", up=middle)
    await _new(ctx, "OdLoose", up=middle)

    before = await _impact("OdTarget", target)
    assert [g["key"] for g in before["groups"]] == ["OdAsk.ref"]
    assert before["blocked"] is False

    after = await _impact("OdTarget", target, OdAsk__ref="cascade")
    policies = {g["key"]: g["policy"] for g in after["groups"]}
    assert policies == {"OdAsk.ref": "cascade", "OdLeaf.up": "restrict", "OdLoose.up": "keep"}
    assert after["blocked"] is True
    assert next(g for g in after["groups"] if g["key"] == "OdAsk.ref")["choices"]


async def test_impact_offers_no_cascade_without_the_right_to_delete(ctx, od):
    from tests.support import acting_as, make_user

    await _save(_dt("OdAskLocked", _link("ask"), permissions=READ_ONLY))
    target = await _new(ctx, "OdTarget")
    await _new(ctx, "OdAskLocked", ref=target)
    with acting_as(make_user("clerk@example.com", ["Od Clerk"])):
        impact = await _impact("OdTarget", target)
    assert impact["groups"][0]["choices"] == ["clear", "keep"]


async def test_impact_total_counts_fields_without_a_rule(ctx, od):
    target = await _new(ctx, "OdTarget")
    for _ in range(3):
        await _new(ctx, "OdKeep", ref=target)
    impact = await _impact("OdTarget", target)
    assert impact["total"] == 3
    assert impact["groups"][0]["count"] == 3


async def test_impact_of_a_large_cascade(ctx, od, monkeypatch):
    """Names are queried in chunks; the documents that go too are left out."""
    from grunt.document import on_delete

    monkeypatch.setattr(on_delete, "IN_CHUNK", 2)
    await _save(
        _dt("OdLoose", _f("up", "Link", options="OdCascade"), _f("twin", "Link", options="OdLoose"))
    )
    target = await _new(ctx, "OdTarget")
    for _ in range(5):
        middle = await _new(ctx, "OdCascade", ref=target)
        await _new(ctx, "OdLoose", up=middle)
    await _new(ctx, "OdParent", ref=target, rows=[{"ref": target}])
    counts = {g["key"]: g["count"] for g in (await _impact("OdTarget", target))["groups"]}
    assert counts == {"OdCascade.ref": 5, "OdLoose.up": 5, "OdParent.ref": 1}


# The core's own fields


@pytest.mark.parametrize(
    ("doctype", "fieldname"),
    [
        ("File", "folder"),
        ("FileFolder", "parent_folder"),
        ("File", "storage_remote"),
        ("UserRoleProfile", "role_profile"),
    ],
)
async def test_core_links_restrict(ctx, doctype, fieldname):
    from grunt.metadata.registry import doctype_registry

    dt = await doctype_registry.get_meta(doctype)
    assert next(f for f in dt.fields if f.fieldname == fieldname).on_delete == "restrict"


async def test_folder_with_a_subfolder_is_refused(ctx):
    from grunt.local import require_session_user

    home = {"folder_name": "Od home", "is_home": True, "space_user": require_session_user()}
    root = await _new(ctx, "FileFolder", **home)
    top = await _new(ctx, "FileFolder", folder_name="Od top", parent_folder=root)
    await _new(ctx, "FileFolder", folder_name="Od sub", parent_folder=top)
    with pytest.raises(HTTPException) as exc:
        await ctx.delete_doc("FileFolder", top)
    assert exc.value.status_code == 409


async def _deletion_order(ctx, target: str) -> list[str]:
    from grunt.document.registry import document_registry

    order: list[str] = []

    async def note(self) -> None:
        order.append(self.doctype)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(document_registry.get("OdTarget"), "before_delete", note)
        await ctx.delete_doc("OdTarget", target)
    return order


@pytest.mark.parametrize("holder_first", [True, False])
async def test_cascade_deletes_the_holder_before_what_it_links_to(ctx, od, holder_first):
    """Both go with the target directly; one of them links to the other."""
    holder, other = "OdHolder", "OdOther"
    doctypes = [
        _dt(holder, _link("cascade"), _f("up", "Link", options=other, on_delete="restrict")),
        _dt(other, _link("cascade")),
    ]
    await _save(*(doctypes if holder_first else reversed(doctypes)))
    target = await _new(ctx, "OdTarget")
    up = await _new(ctx, other, ref=target)
    await _new(ctx, holder, ref=target, up=up)
    assert await _deletion_order(ctx, target) == ["OdTarget", holder, other]


async def test_cascade_of_documents_linking_each_other_ends(ctx, od):
    await _save(_dt("OdB", _link("cascade")))
    await _save(
        _dt("OdA", _link("cascade"), _f("b", "Link", options="OdB", on_delete="cascade")),
        _dt("OdC", _f("a", "Link", options="OdA", on_delete="cascade")),
    )
    from grunt.api.v1.meta import save_doctype

    await save_doctype(
        doctype_data=_dt(
            "OdB", _link("cascade"), _f("c", "Link", options="OdC", on_delete="cascade")
        )
    )
    target = await _new(ctx, "OdTarget")
    b = await _new(ctx, "OdB", ref=target)
    a = await _new(ctx, "OdA", ref=target, b=b)
    c = await _new(ctx, "OdC", a=a)
    await ctx.db.set_value("OdB", b, "c", c)
    order = await _deletion_order(ctx, target)
    assert sorted(order) == ["OdA", "OdB", "OdC", "OdTarget"]


@pytest.mark.parametrize("policy", ["restrict", "ask", None])
async def test_other_links_of_a_removed_row_do_not_count(ctx, od, policy):
    """The row goes with the target - so does its second link to it."""
    await _save(
        _dt("OdPair", _link("cascade"), _link(policy, "second"), is_child=True),
        _dt("OdPairs", _f("rows", "Table", options="OdPair")),
    )
    target = await _new(ctx, "OdTarget")
    doc = await _new(ctx, "OdPairs", rows=[{"ref": target, "second": target}])
    impact = await _impact("OdTarget", target)
    assert [g["key"] for g in impact["groups"]] == ["OdPair.ref"]
    await ctx.delete_doc("OdTarget", target)
    assert (await ctx.get_doc("OdPairs", doc))["rows"] == []


@pytest.mark.parametrize("policy", ["clear", "ask"])
@pytest.mark.parametrize("in_child", [False, True])
async def test_clear_refuses_a_field_a_final_state_needs(ctx, od, policy, in_child):
    link = _link(policy, required_on_final=True)
    await _save(
        _dt("OdFinalRow", link, is_child=True),
        _dt("OdFinal", _f("state"), link, _f("rows", "Table", options="OdFinalRow")),
    )
    await ctx.new_doc(
        "Workflow",
        {
            "document_type": "OdFinal",
            "is_active": True,
            "workflow_state_field": "state",
            "states": [
                {"state": "Open", "is_initial": True},
                {"state": "Done", "is_final": True},
            ],
        },
    )
    target, other = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    actions = {"OdFinal.ref": "clear", "OdFinalRow.ref": "clear"} if policy == "ask" else None

    async def holder(state: str, to: str) -> str:
        refs = {"ref": other, "rows": [{"ref": to}]} if in_child else {"ref": to}
        return await _new(ctx, "OdFinal", state=state, **refs)

    done = await holder("Open", target)
    await ctx.db.set_value("OdFinal", done, "state", "Done")
    await _refused(ctx, target, status=422, link_actions=actions)
    doc = await ctx.get_doc("OdFinal", done)
    assert target in str([doc["ref"], doc["rows"]])

    free = await _new(ctx, "OdTarget")
    await holder("Open", free)
    await ctx.delete_doc("OdTarget", free, link_actions=actions)


async def test_impact_offers_cascade_only_when_every_document_may_be_deleted(ctx, od):
    from tests.support import acting_as, make_user

    await _save(
        _dt(
            "OdAskOwn",
            _f("kind"),
            _link("ask"),
            permissions=[
                PERMS[0],
                {"role": "Od Clerk", "actions": ["read"]},
                {"role": "Od Clerk", "actions": ["delete"], "match": "kind == 'mine'"},
            ],
        )
    )
    mine, mixed = await _new(ctx, "OdTarget"), await _new(ctx, "OdTarget")
    for target, kind in ((mine, "mine"), (mixed, "mine"), (mixed, "theirs")):
        await _new(ctx, "OdAskOwn", ref=target, kind=kind)
    with acting_as(make_user("clerk@example.com", ["Od Clerk"])):
        assert (await _impact("OdTarget", mine))["groups"][0]["choices"] == [
            "clear",
            "cascade",
            "keep",
        ]
        assert (await _impact("OdTarget", mixed))["groups"][0]["choices"] == ["clear", "keep"]
