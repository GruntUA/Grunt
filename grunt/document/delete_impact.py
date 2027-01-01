"""What deleting documents leads to, for the delete dialogs: :func:`get_delete_impact`."""

from itertools import batched
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from grunt.document import on_delete
from grunt.document.meta import Meta
from grunt.document.on_delete import Group, Plan, Rule, plan_delete, stored_links
from grunt.i18n import _
from grunt.local import session_user
from grunt.metadata.compiler import MULTI_LINK_TABLE
from grunt.metadata.registry import doctype_registry
from grunt.permissions.query import action_predicate
from grunt.permissions.rbac import permission_checker
from grunt.query.nodes import TRUE, In, and_
from grunt.query.query import Query
from grunt.store.lookup import store_for


def _child_owner_map(all_dts: list[Any]) -> dict[str, str]:
    """child DocType name -> first parent DocType that embeds it via a Table field."""
    owner: dict[str, str] = {}
    for dt in all_dts:
        for field in dt.fields:
            if field.has_trait("table") and field.options:
                owner.setdefault(field.options, dt.name)
    return owner


async def get_delete_impact(
    session: AsyncSession,
    doctype: str,
    doc_ids: list[str],
    *,
    link_actions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Summarise what references *doc_ids* - the impact of deleting them.

    Unlike ``link_service.get_backlinks`` (which reads the ``DocLink`` cache, direct
    Link fields only) this scans every DocType's Link fields - including
    those inside child tables - plus MultiLink rows, and returns grouped
    counts::

        {"total": 11, "blocked": false, "groups": [
            {"key": "Employee.department",
             "doctype": "Employee", "label": "Співробітник",
             "field": "department", "field_label": "Відділ",
             "count": 8, "in_child": false, "parent_doctype": null,
             "policy": "keep", "choices": []},
            {"key": null, "doctype": null, "label": "Multiple links", ...
             "count": 3, "policy": "keep", "choices": []},
        ]}

    ``policy`` - what happens to the links (:mod:`grunt.document.on_delete`):
    ``restrict`` (``blocked`` - there is one), ``clear``, ``cascade``,
    ``ask`` (not answered by *link_actions* yet, one of ``choices``) or
    ``keep`` - they become invalid. The links to what the cascade deletes
    are counted too.

    References originating from the documents being deleted themselves are
    excluded - they disappear with the rows.
    """
    ids = [i for i in doc_ids if i]
    if not ids:
        return {"total": 0, "blocked": False, "groups": []}

    all_dts = await doctype_registry.list_all()
    child_owner = _child_owner_map(all_dts)
    plan = await plan_delete(session, doctype, ids, link_actions=link_actions)
    going: dict[str, list[str]] = {}
    for ref_doctype, name in plan.deleting:
        going.setdefault(ref_doctype, []).append(name)

    groups: list[dict[str, Any]] = []

    def add(dt: Any, field: Any, count: int, policy: str, choices: list[str]) -> None:
        in_child = bool(dt.is_child)
        groups.append(
            {
                "key": f"{dt.name}.{field.fieldname}",
                "doctype": dt.name,
                "label": dt.label or dt.name,
                "field": field.fieldname,
                "field_label": field.label or field.fieldname,
                "count": count,
                "in_child": in_child,
                "parent_doctype": child_owner.get(dt.name) if in_child else None,
                "policy": policy,
                "choices": choices,
            }
        )

    for group in plan.groups:
        rule = group.rule
        choices = rule.choices
        if "cascade" in choices and not rule.in_child and not await _may_delete(session, group):
            choices.remove("cascade")
        add(rule.dt, rule.field, len(group.links), group.policy, choices)

    for other_dt in all_dts:
        other_meta = Meta(other_dt)
        for field in other_meta.get_link_fields():
            if field.on_delete or field.options not in going:
                continue
            if field.fieldname not in other_meta.table.c:
                continue
            count = await _count(session, Rule(other_dt, field), going, plan)
            if count:
                add(other_dt, field, count, "keep", [])

    # MultiLink fields without a rule, as one line.
    ml_count = 0
    for other_dt in all_dts:
        for field in Meta(other_dt).get_multilink_fields():
            if not field.on_delete and field.options in going:
                ml_count += await _count(session, Rule(other_dt, field), going, plan)
    if ml_count:
        groups.append(
            {
                "key": None,
                "doctype": None,
                "label": _("Multiple links"),
                "field": None,
                "field_label": None,
                "count": ml_count,
                "in_child": False,
                "parent_doctype": None,
                "policy": "keep",
                "choices": [],
            }
        )

    groups.sort(key=lambda g: g["count"], reverse=True)
    return {
        "total": sum(g["count"] for g in groups),
        "blocked": any(g["policy"] == "restrict" for g in groups),
        "groups": groups,
    }


async def _may_delete(session: AsyncSession, group: Group) -> bool:
    """Whether the user may delete every document holding a link of *group*."""
    dt = group.rule.dt
    if not await permission_checker.check(dt, "delete"):
        return False
    meta = Meta(dt)
    allowed = await action_predicate(session_user(), meta, "delete")
    if allowed is TRUE:
        return True
    store = store_for(meta, session)
    names = list(dict.fromkeys(name for _dt, name in (x.owner for x in group.links)))
    for ids in batched(names, on_delete.IN_CHUNK, strict=False):
        if await store.count(Query(dt.name, where=and_(In("name", ids), allowed))) < len(ids):
            return False
    return True


async def _count(session: AsyncSession, rule: Rule, going: dict[str, list[str]], plan: Plan) -> int:
    """How many links of the field point at documents in *going* - without the
    links of the documents that go too."""
    targets = going[str(rule.field.options)]
    if rule.in_child or rule.dt.name in going:
        # Only here a holder may go as well: look at who holds each link.
        links = await stored_links(session, rule, targets)
        return sum(not plan.goes(rule, x) for x in links)
    total = 0
    for names in batched(targets, on_delete.IN_CHUNK, strict=False):
        if rule.multi:
            ml = MULTI_LINK_TABLE.c
            stmt = select(func.count()).where(
                ml.parent_doctype == rule.dt.name,
                ml.parent_field == rule.field.fieldname,
                ml.link_doctype == rule.field.options,
                ml.link_name.in_(names),
            )
        else:
            table = Meta(rule.dt).table
            stmt = select(func.count()).where(table.c[rule.field.fieldname].in_(names))
        total += await session.scalar(stmt) or 0
    return total
