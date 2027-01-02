"""Every column that holds a user - the registry the move to a stable user id
(#357) rewrites, and the check that no new one slips past it.

A user is referenced by ``User.name`` in:

- ``owner`` / ``modified_by`` of every DocType table (``"standard"``);
- Link fields to ``User`` (``"link"``), in child tables too;
- MultiLink fields to ``User`` - rows of ``grunt_core_multi_link`` (``"multilink"``).

A field that holds a user is a Link to ``User`` - :func:`unregistered_user_fields`
catches one that isn't.

Not here: columns that hold a mail address rather than a user (``EmailQueue.recipient``),
transient rows (the outbox) and the search index, which is rebuilt.
"""

import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Table, and_, func, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from grunt.auth.constants import GUEST_USER_ID, SYSTEM_USER_ID
from grunt.document.meta import Meta
from grunt.metadata.compiler import MULTI_LINK_TABLE
from grunt.metadata.doctype import DocType
from grunt.metadata.field import DocField
from grunt.metadata.registry import doctype_registry

USER = "User"

Kind = Literal["standard", "link", "multilink"]

#: Fields named like a user that hold something else: a mail address, a login
#: on another system, a field name, a count.
NOT_USER_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("EmailAccount", "smtp_user"),
        ("EmailQueue", "recipient"),
        ("NotificationDelivery", "recipient"),
        ("PageWidget", "group_by"),
        ("PageWidget", "sort_by"),
        ("PushSubscription", "user_agent"),
        ("Report", "sort_by"),
        ("StorageRemote", "username"),
        ("UserSession", "user_agent"),
        ("UserSessionLogin", "user_agent"),
    }
)

#: Fields pointing at a document of any DocType by a pair of plain fields
#: (its DocType, its name) - what a DynamicLink field says, without one. A
#: ``User`` document is referenced this way too (a version, a comment, a link).
DOC_REF_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "ActivityLog": (("ref_doctype", "doc_id"),),
    "Bookmark": (("reference_doctype", "reference_id"),),
    "Comment": (("reference_doctype", "reference_id"),),
    "DeletedDocument": (("deleted_doctype", "deleted_name"),),
    "DocFollow": (("reference_doctype", "reference_id"),),
    "DocLike": (("reference_doctype", "reference_id"),),
    "DocLink": (("source_doctype", "source_id"), ("target_doctype", "target_id")),
    "DocVersion": (("ref_doctype", "doc_id"),),
    "DocumentShare": (("doctype_name", "doc_id"),),
    "ErrorLog": (("reference_doctype", "reference_name"),),
    "SharedWith": (("reference_doctype", "reference_id"),),
    "ViewLog": (("ref_doctype", "doc_id"),),
    "WorkflowApproval": (("ref_doctype", "doc_id"),),
}

#: Links to ``DocType`` that name a DocType only - no document of it.
NOT_DOC_REF_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("AssignmentRule", "doctype_target"),
        ("Automation", "ref_doctype"),
        ("ClientScript", "ref_doctype"),
        ("DataExport", "doctype_name"),
        ("DataImport", "doctype_name"),
        ("DocTypeCalendarSource", "ref_doctype"),
        ("DocTypeLink", "link_doctype"),
        ("DocTypeLink", "parent_doctype"),
        ("DocumentNamingRule", "document_type"),
        ("EmailAccount", "append_to"),
        ("EmailTemplate", "reference_doctype"),
        ("FormTour", "reference_doctype"),
        ("IncomingWebhook", "target_doctype"),
        ("MilestoneTracker", "ref_doctype"),
        ("Notification", "ref_doctype"),
        ("OnboardingStep", "reference_doctype"),
        ("OutgoingWebhook", "doctype_name"),
        ("PerfStat", "ref_doctype"),
        ("PerfTrend", "ref_doctype"),
        ("PrintFormat", "ref_doctype"),
        ("Report", "ref_doctype"),
        ("SavedFilter", "ref_doctype"),
        ("ServerScript", "ref_doctype"),
        ("ServiceLevel", "ref_doctype"),
        ("Workflow", "document_type"),
    }
)


def unregistered_doc_refs(doctype: DocType) -> list[str]:
    """Links of *doctype* to ``DocType`` that are neither the DocType of a
    DynamicLink field nor listed in :data:`DOC_REF_FIELDS` /
    :data:`NOT_DOC_REF_FIELDS` - a document reference the move to a stable id
    could miss."""
    dynamic = {f.options for f in doctype.fields if f.has_trait("dynamic_link")}
    paired = {dt for dt, _ in DOC_REF_FIELDS.get(doctype.name, ())}
    return [
        f.fieldname
        for f in doctype.fields
        if f.has_trait("link")
        and f.options == "DocType"
        and f.fieldname not in dynamic | paired
        and (doctype.name, f.fieldname) not in NOT_DOC_REF_FIELDS
    ]


#: A field name that suggests a user: ``user``, ``*_user``, ``owner``, ``*_by``…
_USER_LIKE = re.compile(r"(^|_)(user|users|owner)($|_)|_by$|^(assigned_to|allocated_to)$")
#: Field types whose value can't be a user: numbers, flags, choices, layout.
_NOT_A_VALUE = frozenset({"Int", "Float", "Currency", "Percent", "Check", "Select", "Table"})


@dataclass(frozen=True, slots=True)
class UserRef:
    """One place that holds a user: column *field* of *doctype*'s table (for
    ``"multilink"`` - the ``parent_field`` of its ``grunt_core_multi_link`` rows)."""

    doctype: str
    field: str
    kind: Kind


def _links_to_user(field: DocField) -> bool:
    return field.options == USER and not field.is_virtual


def user_refs_of(doctype: DocType) -> list[UserRef]:
    """The places *doctype* holds a user (none without a table of its own)."""
    if not doctype.has_table:
        return []
    meta = Meta(doctype)
    columns = meta.table.c
    name = doctype.name
    refs = [UserRef(name, col, "standard") for col in ("owner", "modified_by") if col in columns]
    refs += [
        UserRef(name, f.fieldname, "link")
        for f in meta.get_link_fields()
        if _links_to_user(f) and f.fieldname in columns
    ]
    refs += [
        UserRef(name, f.fieldname, "multilink")
        for f in meta.get_multilink_fields()
        if _links_to_user(f)
    ]
    return refs


async def user_references() -> list[UserRef]:
    """Every place a user is held, over all DocTypes of the site."""
    doctypes = await doctype_registry.list_all()
    return [ref for dt in sorted(doctypes, key=lambda d: d.name) for ref in user_refs_of(dt)]


def unregistered_user_fields(doctype: DocType) -> list[str]:
    """Fields of *doctype* named like a user that are neither a link nor listed
    in :data:`NOT_USER_FIELDS` - a user stored where the move to a stable id
    would not find it."""
    return [
        f.fieldname
        for f in doctype.fields
        if _USER_LIKE.search(f.fieldname)
        and f.is_physical
        and f.fieldtype not in _NOT_A_VALUE
        and not (f.has_trait("link") or f.fieldtype == "MultiLink")
        and (doctype.name, f.fieldname) not in NOT_USER_FIELDS
    ]


@dataclass(frozen=True, slots=True)
class UserRefCount:
    """How much of *ref* there is: rows holding a user, and the distinct values
    among them that name no user (``unknown`` - at most :data:`SAMPLE` of them)."""

    ref: UserRef
    rows: int
    unknown_count: int
    unknown: tuple[str, ...]


SAMPLE = 5

#: Users that exist without a ``User`` row - and the ids they had before #357.
_BUILTIN_USERS = (SYSTEM_USER_ID, GUEST_USER_ID, "system@grunt.local", "guest@grunt.local")


async def count_user_refs(session: AsyncSession, refs: list[UserRef]) -> list[UserRefCount]:
    """Count *refs* in the site's database (read-only)."""
    user_meta = await doctype_registry.get_meta(USER)
    if user_meta is None:
        raise LookupError("DocType User is not registered")
    known = select(user_meta.table.c.name)
    out = []
    for ref in refs:
        table, column, extra = await _column_of(ref)
        held = and_(column.is_not(None), column != "", *extra)
        stray = and_(held, column.not_in(known), not_(column.in_(_BUILTIN_USERS)))
        rows = await session.scalar(select(func.count()).select_from(table).where(held))
        unknown_count = await session.scalar(
            select(func.count(column.distinct())).select_from(table).where(stray)
        )
        sample = await session.scalars(
            select(column).where(stray).group_by(column).order_by(column).limit(SAMPLE)
        )
        out.append(UserRefCount(ref, rows or 0, unknown_count or 0, tuple(sample)))
    return out


async def _column_of(ref: UserRef):
    if ref.kind == "multilink":
        ml: Table = MULTI_LINK_TABLE
        extra = (
            ml.c.parent_doctype == ref.doctype,
            ml.c.parent_field == ref.field,
            ml.c.link_doctype == USER,
        )
        return ml, ml.c.link_name, extra
    meta = await doctype_registry.get_meta(ref.doctype)
    if meta is None:
        raise LookupError(f"DocType {ref.doctype} is not registered")
    return meta.table, meta.table.c[ref.field], ()
