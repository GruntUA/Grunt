"""Move a site to stable user ids (#357): every user named by an email gets a
random id, and every place that holds a user is rewritten to it.

One pass over a sync connection - run by the Alembic migration ``0031`` and by
``grunt users migrate-ids`` (with ``--dry-run``: counts only, nothing written).
The caller owns the transaction: everything happens in it or not at all.

What is rewritten (old value → id; the map is built from the ``User`` table,
so a second run finds nothing to do and a later one catches what an app
converted to a Link to ``User`` since):

* ``User.name`` of each user whose name is an address (holds ``@``) - a new
  :func:`new_user_id`; the user keeps the address in ``email``;
* the columns that hold a user (:mod:`grunt.auth.user_refs`): ``owner`` /
  ``modified_by`` of every table, Link fields to ``User``, MultiLink rows -
  any value equal to a user's old name or current ``email``;
* references to a ``User`` document by DocType + id: DynamicLink fields and
  the pairs in :data:`~grunt.auth.user_refs.DOC_REF_FIELDS`, child rows of a
  user (``parent_name``), MultiLink rows of a user;
* JSON values (``_seen``, saved filters, snapshots, settings): a string equal
  to an old value, at any depth, keys included - rows that describe a ``User``
  document itself are left alone (their ``email`` values are addresses);
* the built-in identities' old names (``system@grunt.local``,
  ``guest@grunt.local``) and names that never were users (``Administrator``,
  ``Crystal Finance sync``) → ``system`` / ``guest``.

Values that name no user ("orphans" - users deleted long ago): with
``orphans="archive"`` an address gets an inactive user of its own (its
``full_name`` is the address), so every column ends up holding an id; with
``"keep"`` it stays as it is. Anything else is only reported.

Scripts and conditions (Code fields) naming a user's address are reported, not
rewritten - code is the author's to change.

After the rewrite the sessions are closed (a token carries the old name) and the
global search entries of users are rebuilt on the next ``grunt migrate``. The
caches in Redis are the caller's to drop (:func:`grunt.cache.site.drop_site_caches`).
"""

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import sqlalchemy as sa

from grunt.auth.addresses import normalize_email
from grunt.auth.constants import GUEST_USER_ID, SYSTEM_USER_ID
from grunt.auth.user_refs import DOC_REF_FIELDS, USER
from grunt.db.types import UtcDateTime
from grunt.metadata.compiler import MULTI_LINK_TABLE, get_table_name
from grunt.metadata.doctype import DocType
from grunt.metadata.field import DocField
lazy from grunt.startup.doctypes import bundled_core_doctypes

Orphans = Literal["archive", "keep"]

#: Names that held a user before #357 without being one - and what they become.
LEGACY_NAMES: dict[str, str] = {
    "system@grunt.local": SYSTEM_USER_ID,
    "guest@grunt.local": GUEST_USER_ID,
    "Administrator": SYSTEM_USER_ID,
    "Crystal Finance sync": SYSTEM_USER_ID,
}
BUILTIN_IDS = frozenset({SYSTEM_USER_ID, GUEST_USER_ID})

_META_TABLE = "grunt_metadata_doc_type"
_SEARCH_INDEX = "grunt_search_index"
_SEARCH_STATE = "grunt_search_index_state"
_MAP_TABLE = "_grunt_user_id_map"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CODE_NAMES = re.compile(r"(^|_)(condition|formula|script|query)(_|$)")
_CODE_TYPES = frozenset({"Code", "Data", "SmallText", "Small Text", "Text", "LongText"})
#: Distinct leftover values reported per column.
SAMPLE = 5


def new_user_id() -> str:
    """A fresh ``User.name`` - as ``autoname: hash`` makes one."""
    return uuid.uuid4().hex[:10]


# ── Where users are held ──────────────────────────────────────────────────


@dataclass(slots=True)
class TablePlaces:
    """The places of one table that hold a user."""

    doctype: str
    table: str
    columns: list[str] = field(default_factory=list)  # value = a user
    doc_refs: list[tuple[str, str]] = field(default_factory=list)  # (doctype col, id col)
    json_columns: list[str] = field(default_factory=list)
    code_columns: list[str] = field(default_factory=list)
    child: bool = False  # parent_name of a user's child rows

    @property
    def empty(self) -> bool:
        return not (self.columns or self.doc_refs or self.json_columns or self.code_columns)


def _is_user_link(f: DocField) -> bool:
    return f.has_trait("link") and f.options == USER and not f.is_virtual


def places_of(doctype: DocType, columns: set[str]) -> TablePlaces:
    """Where *doctype*'s table (with *columns*) holds a user."""
    table = doctype.table_name or get_table_name(doctype.module, doctype.name)
    out = TablePlaces(doctype.name, table, child=bool(doctype.is_child))
    out.columns = [c for c in ("owner", "modified_by") if c in columns]
    for f in doctype.fields:
        if f.fieldname not in columns or not f.is_physical:
            continue
        if _is_user_link(f):
            out.columns.append(f.fieldname)
        elif f.has_trait("dynamic_link") and f.options in columns:
            out.doc_refs.append((f.options, f.fieldname))
        elif f.fieldtype == "JSON":
            out.json_columns.append(f.fieldname)
        elif f.fieldtype == "Code" or (
            f.fieldtype in _CODE_TYPES and _CODE_NAMES.search(f.fieldname)
        ):
            out.code_columns.append(f.fieldname)
    out.doc_refs += [pair for pair in DOC_REF_FIELDS.get(doctype.name, ()) if set(pair) <= columns]
    if "_seen" in columns:
        out.json_columns.append("_seen")
    return out


def _merge(stored: DocType, bundled: DocType) -> DocType:
    """The core JSON is newer than what the database stores until the DocType
    sync after Alembic - its fields win, the stored ones (extensions) stay."""
    names = {f.fieldname for f in bundled.fields}
    fields = [*bundled.fields, *(f for f in stored.fields if f.fieldname not in names)]
    return bundled.model_copy(update={"fields": fields})


def site_doctypes(conn: sa.Connection) -> list[DocType]:
    """The site's DocTypes: stored definitions, the core ones merged with
    their bundled JSON."""
    stored: dict[str, DocType] = {}
    if sa.inspect(conn).has_table(_META_TABLE):
        meta = sa.table(_META_TABLE, sa.column("definition", sa.JSON))
        for (definition,) in conn.execute(sa.select(meta.c.definition)):
            data = json.loads(definition) if isinstance(definition, str) else definition
            if not isinstance(data, dict) or not data.get("name"):
                continue
            try:
                stored[data["name"]] = DocType.model_validate(data)
            except ValueError:
                continue
    for dt in bundled_core_doctypes():
        stored[dt.name] = _merge(stored[dt.name], dt) if dt.name in stored else dt
    return [stored[name] for name in sorted(stored)]


def site_places(conn: sa.Connection) -> list[TablePlaces]:
    """Every table of the site that holds a user, one entry per table (DocTypes
    sharing a table are merged)."""
    inspector = sa.inspect(conn)
    existing = set(inspector.get_table_names())
    by_table: dict[str, TablePlaces] = {}
    for dt in site_doctypes(conn):
        if not dt.has_table:
            continue
        table = dt.table_name or get_table_name(dt.module, dt.name)
        if table not in existing:
            continue
        columns = {c["name"] for c in inspector.get_columns(table)}
        places = places_of(dt, columns)
        if table in by_table:
            known = by_table[table]
            known.columns += [c for c in places.columns if c not in known.columns]
            known.doc_refs += [p for p in places.doc_refs if p not in known.doc_refs]
            known.json_columns += [c for c in places.json_columns if c not in known.json_columns]
            known.code_columns += [c for c in places.code_columns if c not in known.code_columns]
            known.child = known.child or places.child
        elif not places.empty or places.child:
            by_table[table] = places
    return [by_table[t] for t in sorted(by_table)]


# ── The report ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Change:
    doctype: str
    column: str
    kind: str  # "user" | "doc_ref" | "child" | "json" | "multilink"
    rows: int


@dataclass(frozen=True, slots=True)
class CodeLiteral:
    """An address of a user in code: *doctype* *name*, field *column*."""

    doctype: str
    name: str
    column: str
    value: str


@dataclass(slots=True)
class Report:
    dry_run: bool
    renamed: dict[str, str] = field(default_factory=dict)  # old name -> id
    archived: dict[str, str] = field(default_factory=dict)  # address -> id
    changes: list[Change] = field(default_factory=list)
    literals: list[CodeLiteral] = field(default_factory=list)
    #: (doctype, column) -> values naming no user once done (a sample).
    leftovers: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    sessions_closed: int = 0

    @property
    def rows(self) -> int:
        return sum(c.rows for c in self.changes)

    @property
    def done(self) -> bool:
        """Nothing (more) to rewrite."""
        return not (self.renamed or self.archived or self.rows)


# ── The pass ──────────────────────────────────────────────────────────────


def _user_table(places: list[TablePlaces]) -> str | None:
    return next((p.table for p in places if p.doctype == USER), None)


def _replace_deep(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_replace_deep(v, mapping) for v in value]
    if isinstance(value, dict):
        return {mapping.get(k, k): _replace_deep(v, mapping) for k, v in value.items()}
    return value


class _Pass:
    def __init__(
        self,
        conn: sa.Connection,
        *,
        dry_run: bool,
        orphans: Orphans,
        make_id: Callable[[], str],
    ) -> None:
        self.conn = conn
        self.dry_run = dry_run
        self.orphans = orphans
        self.make_id = make_id
        self.report = Report(dry_run=dry_run)
        self.places = site_places(conn)
        self.taken: set[str] = set()

    # ids

    def _fresh_id(self) -> str:
        while (new := self.make_id()) in self.taken:
            pass
        self.taken.add(new)
        return new

    def build_map(self, user_table: str) -> dict[str, str]:
        users = sa.table(user_table, sa.column("name"), sa.column("email"))
        rows = self.conn.execute(sa.select(users.c.name, users.c.email)).all()
        self.taken = {name for name, _ in rows} | BUILTIN_IDS
        for name, _ in rows:
            if "@" in name:
                self.report.renamed[name] = self._fresh_id()
        mapping = dict(self.report.renamed)
        # What the built-in identities wrote stays theirs, even when a stored
        # row carries their old address (it gets an id of its own, above); a
        # real user named like a legacy non-address ("Administrator") keeps it.
        mapping.update(
            {old: new for old, new in LEGACY_NAMES.items() if "@" in old or old not in self.taken}
        )
        for name, email in rows:
            current: str = self.report.renamed.get(name) or name
            if email and email != current and email not in mapping:
                mapping[email] = current
        return mapping

    def _user_columns(self) -> Iterable[tuple[TablePlaces, sa.TableClause, sa.ColumnClause]]:
        for p in self.places:
            table = sa.table(p.table, *(sa.column(c) for c in p.columns))
            for c in p.columns:
                yield p, table, table.c[c]

    def _ml_columns(self) -> list[tuple[sa.Column, sa.ColumnElement[bool]]]:
        ml = MULTI_LINK_TABLE
        if not sa.inspect(self.conn).has_table(ml.name):
            return []
        return [
            (ml.c.link_name, ml.c.link_doctype == USER),
            (ml.c.parent_name, ml.c.parent_doctype == USER),
        ]

    def resolve_orphans(self, mapping: dict[str, str], user_table: str) -> None:
        """Values of the user columns that name no user: a user's address in
        other case is that user; another address gets an inactive user
        (``orphans="archive"``) - the rest is reported later."""
        known = self.taken | set(mapping) | set(mapping.values())
        found: set[str] = set()
        columns = [(col, sa.true()) for _, _, col in self._user_columns()]
        columns += [(col, where) for col, where in self._ml_columns()[:1]]
        for col, where in columns:
            query = sa.select(col).where(where, col.like("%@%")).distinct()
            found.update(v for (v,) in self.conn.execute(query) if v not in known)
        now = datetime.now(UTC)
        users = sa.table(
            user_table,
            sa.column("created_at", UtcDateTime()),
            sa.column("modified_at", UtcDateTime()),
            *(
                sa.column(c)
                for c in (
                    "name",
                    "owner",
                    "modified_by",
                    "email",
                    "full_name",
                    "first_name",
                    "is_active",
                    "signup_state",
                )
            ),
        )
        by_address = {k.lower(): v for k, v in mapping.items() if "@" in k}
        for address in sorted(found):
            if (same := by_address.get(address.lower())) is not None:
                mapping[address] = same
                continue
            if self.orphans != "archive" or not _EMAIL.fullmatch(address):
                continue
            new = self._fresh_id()
            self.report.archived[address] = new
            mapping[address] = new
            by_address[address.lower()] = new  # its other spellings join it
            if not self.dry_run:
                self.conn.execute(
                    sa.insert(users).values(
                        name=new,
                        owner=SYSTEM_USER_ID,
                        created_at=now,
                        modified_at=now,
                        modified_by=SYSTEM_USER_ID,
                        email=normalize_email(address),
                        full_name=address,
                        first_name=address,
                        is_active=False,
                        signup_state="approved",
                    )
                )

    # rewriting

    def _update(
        self,
        doctype: str,
        kind: str,
        table: Any,
        col: Any,
        where: sa.ColumnElement[bool],
        keys: list[str],
        map_table: sa.Table | None,
    ) -> None:
        if map_table is None:  # dry run: count
            cond = sa.and_(where, col.in_(keys))
            rows = self.conn.scalar(sa.select(sa.func.count()).select_from(table).where(cond))
        else:
            cond = sa.and_(where, col.in_(sa.select(map_table.c.old)))
            new = sa.select(map_table.c.new).where(map_table.c.old == col).scalar_subquery()
            rows = self.conn.execute(sa.update(table).where(cond).values({col.name: new})).rowcount
        if rows:
            self.report.changes.append(Change(doctype, col.name, kind, int(rows)))

    def rewrite(self, mapping: dict[str, str], user_table: str) -> None:
        keys = sorted(mapping)
        map_table = None if self.dry_run else self._create_map(mapping)
        try:
            if not self.dry_run:
                users = sa.table(user_table, sa.column("name"))
                for old, new in self.report.renamed.items():
                    self.conn.execute(sa.update(users).where(users.c.name == old).values(name=new))
            for p, table, col in self._user_columns():
                self._update(p.doctype, "user", table, col, sa.true(), keys, map_table)
            for p in self.places:
                for dt_col, id_col in p.doc_refs:
                    t = sa.table(p.table, sa.column(dt_col), sa.column(id_col))
                    where = t.c[dt_col] == USER
                    self._update(p.doctype, "doc_ref", t, t.c[id_col], where, keys, map_table)
                if p.child:
                    t = sa.table(p.table, sa.column("parent_doctype"), sa.column("parent_name"))
                    where = t.c.parent_doctype == USER
                    self._update(p.doctype, "child", t, t.c.parent_name, where, keys, map_table)
            for col, where in self._ml_columns():
                ml = MULTI_LINK_TABLE
                self._update("MultiLink", "multilink", ml, col, where, keys, map_table)
            for p in self.places:
                for c in p.json_columns:
                    self._rewrite_json(p, c, mapping)
        finally:
            if map_table is not None:
                map_table.drop(self.conn)

    def _create_map(self, mapping: dict[str, str]) -> sa.Table:
        table = sa.Table(
            _MAP_TABLE,
            sa.MetaData(),
            sa.Column("old", sa.String(255), primary_key=True),
            sa.Column("new", sa.String(255), nullable=False),
            prefixes=["TEMPORARY"],
        )
        table.drop(self.conn, checkfirst=True)
        table.create(self.conn)
        rows = [{"old": k, "new": v} for k, v in mapping.items()]
        for i in range(0, len(rows), 500):
            self.conn.execute(sa.insert(table), rows[i : i + 500])
        return table

    def _rewrite_json(self, p: TablePlaces, column: str, mapping: dict[str, str]) -> None:
        if p.doctype == USER:  # its JSON holds no user
            return
        t = sa.table(p.table, sa.column("name"), sa.column(column, sa.JSON))
        col = t.c[column]
        cond = sa.cast(col, sa.Text).like("%@%")
        for dt_col, _ in p.doc_refs:  # a User's own snapshot: its addresses stay
            ref = sa.column(dt_col)
            cond = sa.and_(cond, sa.or_(ref.is_(None), ref != USER))
        changed = 0
        for name, value in self.conn.execute(sa.select(t.c.name, col).where(cond)):
            data = json.loads(value) if isinstance(value, str) else value
            new = _replace_deep(data, mapping)
            if new == data:
                continue
            changed += 1
            if not self.dry_run:
                self.conn.execute(sa.update(t).where(t.c.name == name).values({column: new}))
        if changed:
            self.report.changes.append(Change(p.doctype, column, "json", changed))

    # what is left

    def find_literals(self, mapping: dict[str, str]) -> None:
        for p in self.places:
            for c in p.code_columns:
                t = sa.table(p.table, sa.column("name"), sa.column(c))
                query = sa.select(t.c.name, t.c[c]).where(t.c[c].like("%@%"))
                for name, text in self.conn.execute(query):
                    for value in sorted(set(_EMAIL.findall(str(text or "")))):
                        if value in mapping:
                            self.report.literals.append(CodeLiteral(p.doctype, name, c, value))

    def find_leftovers(self, mapping: dict[str, str]) -> None:
        """Values of the user columns that will name no user."""
        user_table = _user_table(self.places)
        if user_table is None:
            return
        users = sa.table(user_table, sa.column("name"))
        valid = sa.select(users.c.name)
        resolved = set(mapping) if self.dry_run else set()
        ignored = [*BUILTIN_IDS, *(mapping.values() if self.dry_run else ())]

        def stray(col: Any, where: sa.ColumnElement[bool]) -> list[str]:
            query = (
                sa.select(col)
                .where(where, col.is_not(None), col != "", col.not_in(valid), col.not_in(ignored))
                .group_by(col)
                .order_by(col)
            )
            return [v for (v,) in self.conn.execute(query) if v not in resolved][:SAMPLE]

        found = [
            ((p.doctype, col.name), stray(col, sa.true())) for p, _, col in self._user_columns()
        ]
        # MultiLinks to User (not the lists of User documents themselves).
        found += [
            (("MultiLink", col.name), stray(col, where)) for col, where in self._ml_columns()[:1]
        ]
        self.report.leftovers.update((key, values) for key, values in found if values)

    def close_sessions(self) -> None:
        session = next((p for p in self.places if p.doctype == "UserSession"), None)
        if session is None:
            return
        t = sa.table(session.table, sa.column("is_active"))
        active = t.c.is_active == sa.true()
        if self.dry_run:
            rows = self.conn.scalar(sa.select(sa.func.count()).select_from(t).where(active))
        else:
            rows = self.conn.execute(sa.update(t).where(active).values(is_active=False)).rowcount
        self.report.sessions_closed = int(rows or 0)

    def stale_search(self) -> None:
        """Users' search entries carry the old names: drop them and mark the
        DocType stale - the next ``grunt migrate`` reindexes it."""
        if self.dry_run:
            return
        tables = set(sa.inspect(self.conn).get_table_names())
        if _SEARCH_INDEX in tables:
            index = sa.table(_SEARCH_INDEX, sa.column("doctype"))
            self.conn.execute(sa.delete(index).where(index.c.doctype == USER))
        if _SEARCH_STATE in tables:
            state = sa.table(_SEARCH_STATE, sa.column("doctype"), sa.column("signature"))
            self.conn.execute(sa.update(state).where(state.c.doctype == USER).values(signature=""))

    def run(self) -> Report:
        user_table = _user_table(self.places)
        if user_table is None:
            return self.report
        mapping = self.build_map(user_table)
        self.resolve_orphans(mapping, user_table)
        self.rewrite(mapping, user_table)
        self.find_literals(mapping)
        self.find_leftovers(mapping)
        if self.report.renamed:
            self.close_sessions()
            self.stale_search()
        return self.report


def migrate_user_ids(
    conn: sa.Connection,
    *,
    dry_run: bool = False,
    orphans: Orphans = "archive",
    make_id: Callable[[], str] = new_user_id,
) -> Report:
    """Run the pass on *conn* - inside the caller's transaction. ``dry_run``
    only counts: nothing is written."""
    return _Pass(conn, dry_run=dry_run, orphans=orphans, make_id=make_id).run()


def summary(report: Report) -> list[str]:
    """The report as lines for a terminal or a migration log."""
    verb = "would be" if report.dry_run else "were"
    lines = [
        f"{len(report.renamed)} users {verb} given a new id, "
        f"{len(report.archived)} inactive users {verb} made for addresses with no user.",
    ]
    per_kind: dict[str, int] = defaultdict(int)
    for c in report.changes:
        per_kind[c.kind] += c.rows
    kinds = ", ".join(f"{k} {n}" for k, n in sorted(per_kind.items()))
    lines.append(f"{report.rows} values {verb} rewritten" + (f" ({kinds})." if kinds else "."))
    lines += [f"  {c.doctype}.{c.column} [{c.kind}]: {c.rows}" for c in report.changes]
    if report.archived:
        lines.append("Inactive users for addresses with no user:")
        lines += [f"  {address} -> {new}" for address, new in sorted(report.archived.items())]
    if report.sessions_closed:
        lines.append(f"{report.sessions_closed} sessions {verb} closed (sign in again).")
    if report.leftovers:
        lines.append("Values that name no user (left as they are):")
        lines += [
            f"  {dt}.{col}: {', '.join(values)}"
            for (dt, col), values in sorted(report.leftovers.items())
        ]
    if report.literals:
        lines.append("Code naming a user by address (change it to the id by hand):")
        lines += [
            f"  {lit.doctype} {lit.name}.{lit.column}: {lit.value} -> id of that user"
            for lit in report.literals
        ]
    return lines
