"""What happens to the links when their target is deleted - ``DocField.on_delete``.

:func:`plan_delete` walks the whole chain of a delete without writing: which
documents go with it, which fields are emptied, what refuses it.
:func:`apply_plan` refuses or carries it out. The delete pipeline calls both
after ``replace_with`` and the ``before_delete`` hooks: nothing is left for the
rules once the links were moved to another document, and a hook that refuses
leaves the linked documents alone. The delete dialog shows the same plan
(:mod:`grunt.document.delete_impact`).

A field without a rule is not looked at: its link stays.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import batched
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.db.written import written
from grunt.document.aggregate import compute_aggregations
from grunt.document.formula import compute_formulas
from grunt.document.guards import check_write
from grunt.document.links import link_service
from grunt.document.meta import Meta
from grunt.document.pipeline import validation_errors
from grunt.document.registry import document_registry
from grunt.document.update_side_effects import fire_update_services, record_update_changes
from grunt.errors import APIError, conflict, unprocessable
from grunt.i18n import _
from grunt.local import require_session_user, stamp_user
from grunt.metadata.compiler import MULTI_LINK_TABLE
from grunt.metadata.field import DocField
from grunt.metadata.registry import doctype_registry
from grunt.storage.references import release_dropped_files

type Ref = tuple[str, str]  # (doctype, name)
type LinkActions = dict[str, str]  # "<DocType>.<fieldname>" -> clear | cascade | keep

IN_CHUNK = 500


@dataclass
class Rule:
    """A field with ``on_delete`` and the DocType holding it."""

    dt: Any
    field: DocField

    @property
    def key(self) -> str:
        return f"{self.dt.name}.{self.field.fieldname}"

    @property
    def multi(self) -> bool:
        return self.field.fieldtype == "MultiLink"

    @property
    def in_child(self) -> bool:
        return bool(self.dt.is_child)

    @property
    def choices(self) -> list[str]:
        """What ``ask`` may be answered with here."""
        if self.field.on_delete != "ask":
            return []
        out = [] if self.field.required else ["clear"]
        return [*out, *([] if self.multi else ["cascade"]), "keep"]


@dataclass
class Link:
    """One stored link: the row holding it and the document it belongs to."""

    row: str
    owner: Ref
    target: str


@dataclass
class Group:
    """The links of one field and what happens to them."""

    rule: Rule
    policy: str  # restrict | clear | cascade | ask (not answered) | keep
    links: list[Link]


@dataclass
class Plan:
    deleting: set[Ref]  # the documents asked for and everything the cascade reaches
    # The cascade, in the order to delete: a holder before what it links to.
    dependents: list[Ref] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    rows: set[Ref] = field(default_factory=set)  # the child rows the cascade removes

    def goes(self, rule: Rule, link: Link) -> bool:
        """Whether the holder of *link* - its document or its row - is deleted too."""
        return link.owner in self.deleting or (rule.dt.name, link.row) in self.rows


def rules_for(doctypes: Iterable[Any], target: str) -> Iterator[Rule]:
    """The fields of *doctypes* with a rule for deleting a *target* document."""
    for dt in doctypes:
        if not dt.has_table:
            continue
        for f in dt.fields:
            if (
                f.on_delete
                and f.options == target
                and (f.is_physical or f.fieldtype == "MultiLink")
            ):
                yield Rule(dt, f)


async def plan_delete(
    session: AsyncSession,
    doctype: str,
    names: Iterable[str],
    *,
    link_actions: LinkActions | None = None,
    deleting: set[Ref] | None = None,
) -> Plan:
    """What deleting *names* leads to. Reads only.

    *link_actions* answers the fields that ``ask``. *deleting* - documents
    that go in the same operation (a bulk selection, the cascade this delete
    is part of): their links neither block nor need a change.
    """
    roots = list(dict.fromkeys(str(n) for n in names))
    plan = Plan(deleting={*(deleting or ()), *((doctype, n) for n in roots)})
    doctypes = await doctype_registry.list_all()
    found: dict[str, Group] = {}
    dependents: list[Ref] = []  # nearest first
    holders: dict[Ref, list[Ref]] = defaultdict(list)
    queue: list[tuple[str, list[str]]] = [(doctype, roots)]
    while queue:
        target, ids = queue.pop(0)
        for rule in rules_for(doctypes, target):
            links = await stored_links(session, rule, ids)
            if not links:
                continue
            for link in links:
                holders[target, link.target].append(link.owner)
            policy = _policy(rule, link_actions or {})
            if policy == "cascade" and rule.in_child:
                plan.rows.update((rule.dt.name, x.row) for x in links)
            elif policy == "cascade":
                links = [x for x in links if x.owner not in plan.deleting]
                fresh = list(dict.fromkeys(x.owner for x in links))
                plan.deleting.update(fresh)
                dependents.extend(fresh)
                if fresh:
                    queue.append((rule.dt.name, [name for _dt, name in fresh]))
            found.setdefault(rule.key, Group(rule, policy, [])).links.extend(links)

    for group in found.values():
        # Known only now: a document met early may be deleted further down.
        if group.policy != "cascade":
            group.links = [x for x in group.links if not plan.goes(group.rule, x)]
        elif group.rule.in_child:
            group.links = [x for x in group.links if x.owner not in plan.deleting]
        if group.links:
            plan.groups.append(group)
    plan.dependents = _holders_first(dependents, holders)
    return plan


def _holders_first(refs: list[Ref], holders: dict[Ref, list[Ref]]) -> list[Ref]:
    """*refs* (nearest first) ordered so that the documents linking to one come
    before it: its hooks don't find them any more, theirs still find it.
    Documents linking each other in a circle go in the order they are met."""
    left = set(refs)
    out: list[Ref] = []
    for ref in refs:
        if ref not in left:
            continue
        left.discard(ref)
        stack = [(ref, iter(holders.get(ref, ())))]
        while stack:
            current, rest = stack[-1]
            holder = next((h for h in rest if h in left), None)
            if holder is None:
                out.append(current)
                stack.pop()
            else:
                left.discard(holder)
                stack.append((holder, iter(holders.get(holder, ()))))
    return out


def _policy(rule: Rule, actions: LinkActions) -> str:
    policy = str(rule.field.on_delete)
    action = actions.get(rule.key)
    if policy != "ask" or not action:
        return policy
    if action not in rule.choices:
        raise APIError(
            400,
            "BAD_REQUEST",
            _("“%(action)s” is not available for the field “%(field)s”")
            % {"action": action, "field": _caption(rule)},
        )
    return action


async def stored_links(session: AsyncSession, rule: Rule, targets: list[str]) -> list[Link]:
    """The stored links of *rule*'s field to *targets*."""
    out: list[Link] = []
    dt = rule.dt
    for ids in batched(targets, IN_CHUNK, strict=False):
        if rule.multi:
            ml = MULTI_LINK_TABLE.c
            stmt = select(ml.parent_name, ml.link_name).where(
                ml.parent_doctype == dt.name,
                ml.parent_field == rule.field.fieldname,
                ml.link_doctype == rule.field.options,
                ml.link_name.in_(ids),
            )
            rows = (await session.execute(stmt)).all()
            out += [Link(str(name), (dt.name, str(name)), str(to)) for name, to in rows]
            continue
        table = Meta(dt).table
        col = table.c[rule.field.fieldname]
        owner = [table.c.parent_doctype, table.c.parent_name] if rule.in_child else []
        rows = (await session.execute(select(table.c.name, col, *owner).where(col.in_(ids)))).all()
        for name, to, *parent in rows:
            ref = (str(parent[0]), str(parent[1])) if parent else (dt.name, str(name))
            out.append(Link(str(name), ref, str(to)))
    return out


async def apply_plan(
    session: AsyncSession,
    engine: AsyncEngine,
    plan: Plan,
    *,
    link_actions: LinkActions | None = None,
) -> None:
    """Refuse the delete (before any write) or carry out everything but the
    delete of the documents asked for - all of it or nothing."""
    _refuse(plan)
    if not plan.groups:
        return
    async with session.begin_nested():
        await _change_links(session, engine, plan)
        for doctype, name in plan.dependents:
            if not await _exists(session, doctype, name):
                continue  # the hook of another dependent has deleted it
            controller = document_registry.get(doctype)
            doc = controller(doctype, {"name": name}, session=session, engine=engine)
            await doc._delete(link_actions=link_actions, deleting=plan.deleting)


def _refuse(plan: Plan) -> None:
    def listed(policy: str) -> str:
        return "; ".join(
            f"{_caption(g.rule)}: {len(g.links)}" for g in plan.groups if g.policy == policy
        )

    parts = []
    if blocked := listed("restrict"):
        parts.append(_("Can't delete - other documents need it: %(links)s") % {"links": blocked})
    if open_ := listed("ask"):
        parts.append(_("Choose what to do with the links: %(links)s") % {"links": open_})
    if parts:
        raise conflict(". ".join(parts))


def _caption(rule: Rule) -> str:
    return f"{rule.dt.label or rule.dt.name} · {rule.field.label or rule.field.fieldname}"


async def _change_links(session: AsyncSession, engine: AsyncEngine, plan: Plan) -> None:
    """Empty the fields and remove the child rows of *plan*.

    Written directly: the documents' save hooks don't run. A write guard may
    still refuse (a signed document stays as signed), and a final workflow state
    keeps the fields it needs; computed fields, history, search entries and
    backlinks follow.
    """
    groups = [
        g for g in plan.groups if g.policy == "clear" or (g.policy == "cascade" and g.rule.in_child)
    ]
    owners = list(dict.fromkeys(x.owner for g in groups for x in g.links))
    before = {ref: await _stored(session, engine, ref) for ref in owners}
    session_user = require_session_user()
    for (doctype, name), existing in before.items():
        if existing is not None:
            changes = await _changes(groups, (doctype, name), existing)
            await check_write("update", doctype, existing, changes, session_user)
            await _check_valid((doctype, name), changes, existing)

    for group in groups:
        await _write(session, group)
        if group.rule.in_child:
            await written(group.rule.dt.name, [x.row for x in group.links])

    user = stamp_user(session_user)
    touched: dict[str, list[str]] = defaultdict(list)
    for doctype, name in owners:
        touched[doctype].append(name)
    for doctype, names in touched.items():
        dt = await doctype_registry.get_meta(doctype)
        if dt is None:
            continue
        # An open form must notice that its copy is outdated.
        stamp = {"modified_at": datetime.now(UTC), "modified_by": user}
        for ids in batched(names, IN_CHUNK, strict=False):
            await session.execute(update(dt.table).where(dt.table.c.name.in_(ids)).values(**stamp))
        await written(doctype, names)
        for name in names:
            existing = before[doctype, name]
            if existing is not None:
                await _recompute(session, engine, dt, name)
            result = await _stored(session, engine, (doctype, name))
            if existing is None or result is None:
                continue
            await record_update_changes(
                session=session,
                engine=engine,
                doctype_name=doctype,
                real_id=name,
                dt=dt,
                existing=existing,
                result=result,
                user=user,
            )
            await release_dropped_files(doctype, existing, result)
            await fire_update_services(
                session=session, doctype_name=doctype, dt=dt.doc, result=result
            )
            await link_service.sync_links(session, doctype, name, result)


async def _check_valid(owner: Ref, changes: dict[str, Any], existing: dict[str, Any]) -> None:
    dt = await doctype_registry.get_meta(owner[0])
    if dt is None:
        return
    if errors := await validation_errors(dt, changes, existing):
        raise unprocessable(
            _("Can't empty the link in %(doctype)s “%(name)s”: %(errors)s")
            % {"doctype": dt.label or dt.name, "name": owner[1], "errors": "; ".join(errors)}
        )


async def _changes(groups: list[Group], owner: Ref, existing: dict[str, Any]) -> dict[str, Any]:
    """What *groups* change in the document *owner*, as a save would submit it."""
    changes: dict[str, Any] = {}
    dt = await doctype_registry.get_meta(owner[0])
    for group in groups:
        rule, fieldname = group.rule, group.rule.field.fieldname
        links = [x for x in group.links if x.owner == owner]
        if not links or dt is None:
            continue
        if rule.multi:
            gone = {x.target for x in links}
            changes[fieldname] = [v for v in existing.get(fieldname) or [] if v not in gone]
        elif not rule.in_child:
            changes[fieldname] = None
        else:
            rows = {x.row for x in links}
            for table in dt.get_child_table_fields():
                if table.options != rule.dt.name:
                    continue
                current = changes.get(table.fieldname, existing.get(table.fieldname)) or []
                changes[table.fieldname] = (
                    [r for r in current if r.get("name") not in rows]
                    if group.policy == "cascade"
                    else [{**r, fieldname: None} if r.get("name") in rows else r for r in current]
                )
    return changes


async def _recompute(session: AsyncSession, engine: AsyncEngine, dt: Any, name: str) -> None:
    """The totals over child rows and the formulas of a changed document."""
    totals = await compute_aggregations(session, dt.doc, name)
    if totals:
        await session.execute(update(dt.table).where(dt.table.c.name == name).values(**totals))
    formulas = [f.fieldname for f in dt.get_formula_fields() if f.fieldname in dt.table.c]
    if not formulas:
        return
    stored = await _stored(session, engine, (dt.name, name))
    if stored is None:
        return
    row = await compute_formulas(dt.doc, dict(stored))
    values = {f: row.get(f) for f in formulas if row.get(f) != stored.get(f)}
    if values:
        await session.execute(update(dt.table).where(dt.table.c.name == name).values(**values))


async def _exists(session: AsyncSession, doctype: str, name: str) -> bool:
    dt = await doctype_registry.get_meta(doctype)
    if dt is None:
        return False
    return bool(await session.scalar(select(dt.table.c.name).where(dt.table.c.name == name)))


async def _write(session: AsyncSession, group: Group) -> None:
    rule = group.rule
    if rule.multi:
        ml = MULTI_LINK_TABLE
        by_target: dict[str, list[str]] = defaultdict(list)
        for link in group.links:
            by_target[link.target].append(link.row)
        for target, rows in by_target.items():
            for ids in batched(rows, IN_CHUNK, strict=False):
                await session.execute(
                    delete(ml).where(
                        ml.c.parent_doctype == rule.dt.name,
                        ml.c.parent_field == rule.field.fieldname,
                        ml.c.parent_name.in_(ids),
                        ml.c.link_doctype == rule.field.options,
                        ml.c.link_name == target,
                    )
                )
        return
    table = Meta(rule.dt).table
    for ids in batched([x.row for x in group.links], IN_CHUNK, strict=False):
        if group.policy == "cascade":
            await session.execute(delete(table).where(table.c.name.in_(ids)))
        else:
            await session.execute(
                update(table).where(table.c.name.in_(ids)).values({rule.field.fieldname: None})
            )


async def _stored(session: AsyncSession, engine: AsyncEngine, ref: Ref) -> dict[str, Any] | None:
    """The document *ref*, or None for a child row whose parent is gone."""
    doctype, name = ref
    controller = document_registry.get(doctype)
    doc = controller(doctype, {"name": name}, session=session, engine=engine)
    try:
        return await doc._load_existing(name)
    except APIError as exc:
        if exc.status_code != 404:
            raise
        return None
