"""Role-based access facts for a (doctype, user) pair.

`PermissionChecker.check()`/`.hidden_fields()` (rbac.py) and
`read_predicate()` (query.py) each independently re-derived the same
thing: which `DocPermission` rows a user's roles actually match. Wrapping
that here means the three call sites can't drift the way `PermissionMatch`'s
two evaluation modes already had.

No role, including "System Manager", bypasses permission rows outright -
access is always decided by matching rows. Most DocTypes grant System
Manager unrestricted CRUD via an explicit `{"role": "System Manager", ...}`
row, but a few (read-only logs, audit trails) deliberately don't grant
write/create/delete to anyone, System Manager included - a blanket
role-based bypass would silently defeat that.

The one exception is the internal SYSTEM_USER identity (`grunt.system_context()`
- background tasks, hooks, migrations): it bypasses permission rows entirely,
same as before. That's an unrelated, non-human concern from "how do people
get admin rights" - it's what lets the framework itself write to doctypes
(like ErrorLog) that intentionally grant no write access to any real role.

The module depends on nothing above it: the user is their id and roles
(looked up by :func:`grunt.permissions.roles.role_access`), the DocType is
described by what it reads of it (:class:`Target`), so every layer can ask it
without an import cycle.
"""

from collections.abc import Collection, Mapping, Sequence
from typing import Any, Protocol

from grunt.auth.constants import SYSTEM_USER_ID
from grunt.metadata.permission import DocPermission

#: A role's scope: documents linked to ``value`` of DocType ``doctype``.
Scope = tuple[str, str]


class Target(Protocol):
    """What is asked about - a ``DocType`` model or its ``Meta``."""

    @property
    def name(self) -> str:
        """The DocType name."""
        raise NotImplementedError

    @property
    def permissions(self) -> Sequence[DocPermission]:
        """The DocType's permission rows."""
        raise NotImplementedError

    @property
    def fields(self) -> Sequence[Any]:
        """The DocType's fields (``fieldname``, ``default``)."""
        raise NotImplementedError


class RoleAccess:
    """Role-based access facts for *user* (a ``User`` id) holding *roles* on *doctype*,
    computed once. :func:`grunt.permissions.roles.role_access` looks the roles up."""

    def __init__(
        self,
        doctype: Target,
        user: str | None,
        roles: Collection[str],
        scopes: Mapping[str, Collection[Scope]] | None = None,
    ) -> None:
        self.doctype = doctype
        self.user = user
        self.user_roles: frozenset[str] = frozenset(roles)
        #: Roles the user holds only within scopes (every assignment of the
        #: role has one) -> those scopes. A role held anywhere isn't here.
        self.scopes: dict[str, frozenset[Scope]] = {
            role: frozenset(found) for role, found in (scopes or {}).items() if found
        }

    def scope_fields(self, scope_doctype: str) -> list[str]:
        """Fields of the DocType that place a document in a *scope_doctype* scope:
        ``name`` when it is that DocType, and its Link fields to it (a field
        flagged ``ignore_scope`` is a free reference, not a scope)."""
        names = ["name"] if self.doctype.name == scope_doctype else []
        names.extend(
            f.fieldname
            for f in self.doctype.fields
            if getattr(f, "options", None) == scope_doctype
            and _is_link(f)
            and not getattr(f, "ignore_scope", False)
        )
        return names

    def bound_scopes(self, perm: DocPermission) -> dict[str, frozenset[str]]:
        """The scopes narrowing *perm* on this DocType: ``{scope DocType: values}``
        for each scope DocType the DocType links to. Empty - the rule isn't
        narrowed (its role is held everywhere, or no scope applies here)."""
        bound: dict[str, set[str]] = {}
        for scope_doctype, value in self.scopes.get(self._role_of(perm), ()):
            if self.scope_fields(scope_doctype):
                bound.setdefault(scope_doctype, set()).add(value)
        return {dt: frozenset(values) for dt, values in bound.items()}

    @property
    def has_unrestricted_read(self) -> bool:
        """True when a matching permission grants ``read`` with no row ``match`` -
        the user may read every row, not just a filtered subset.

        ``read_predicate()`` and the Link/tree picker gates both need to
        tell "reads everything" apart from "reads only rows matching an
        expression"; ``check(user, dt, "read")`` can't, because with ``doc=None``
        it skips ``match`` and answers True for a row-scoped grant too.
        """
        if self.is_unrestricted:
            return True
        return any(
            perm.grants("read") and not getattr(perm, "match", None) and not self.bound_scopes(perm)
            for perm in self.matching_permissions()
        )

    @property
    def has_explicit_select(self) -> bool:
        """True when a matching permission sets ``select`` explicitly (not merely
        implied by ``read``).

        The Link-picker / tree-picker identifier path checks this to offer an
        unfiltered identifier search even when the user's only ``read`` grant is
        row-scoped: ``match`` is irrelevant there because that path resolves
        identifier columns only and never applies row-level filters.
        """
        if self.is_unrestricted:
            return True
        return any("select" in perm.actions for perm in self.matching_permissions())

    @property
    def hidden_fields(self) -> frozenset[str]:
        """Field names the user may not see - nor write, filter, sort, group or
        search by. A field is hidden only when *every* matching rule that grants
        ``read`` hides it: any rule exposing it makes it visible. Empty when no
        rule grants ``read`` (the read guard refuses then anyway)."""
        if self.is_unrestricted:
            return frozenset()
        hidden: set[str] | None = None
        for perm in self.matching_permissions():
            if not perm.grants("read"):
                continue
            rule = set(getattr(perm, "hidden_fields", None) or [])
            hidden = rule if hidden is None else hidden & rule
        return frozenset(hidden or ())

    @property
    def unqueryable_fields(self) -> frozenset[str]:
        """Field names the user may not filter, sort, group, aggregate or search
        by: the hidden ones and the DocType's ``masked_fields`` (a hook masks
        their values row by row - for every role, so no role may probe them)."""
        doc = getattr(self.doctype, "doc", self.doctype)
        masked = getattr(doc, "masked_fields", None)
        if not masked or self.is_unrestricted:
            return self.hidden_fields
        return self.hidden_fields | frozenset(masked)

    @property
    def gated_fields(self) -> frozenset[str]:
        """Field names some rule of the DocType lists in ``editable_fields``: only
        the roles listing them may change them - for everyone else they are
        read-only, the DocType's ``read_only`` fields included."""
        return frozenset(
            name
            for perm in self.doctype.permissions
            for name in getattr(perm, "editable_fields", None) or ()
        )

    @property
    def editable_fields(self) -> frozenset[str]:
        """The :attr:`gated_fields` the user may change: a matching rule that
        grants ``write`` lists them in ``editable_fields``. The form lifts the
        field's own ``read_only`` for them."""
        if self.is_unrestricted:
            return self.gated_fields
        editable: set[str] = set()
        for perm in self.matching_permissions():
            if perm.grants("write"):
                editable.update(getattr(perm, "editable_fields", None) or ())
        return frozenset(editable - self.readonly_by_rule - self.hidden_fields)

    @property
    def readonly_by_rule(self) -> frozenset[str]:
        """Field names every matching rule that grants ``write`` lists as
        read-only (or hidden) - any rule leaving one writable makes it writable."""
        if self.is_unrestricted:
            return frozenset()
        locked: set[str] | None = None
        for perm in self.matching_permissions():
            if not perm.grants("write"):
                continue
            rule = set(perm.readonly_fields) | set(perm.hidden_fields)
            locked = rule if locked is None else locked & rule
        return frozenset((locked or set()) - self.hidden_fields)

    @property
    def readonly_fields(self) -> frozenset[str]:
        """Field names the user sees but may not change on an existing document:
        every matching rule that grants ``write`` lists it as read-only (or
        hidden) - any rule leaving it writable makes it writable - and the
        :attr:`gated_fields` none of the user's rules lists as editable. Empty
        for the system user."""
        if self.is_unrestricted:
            return frozenset()
        gated = self.gated_fields - self.editable_fields - self.hidden_fields
        return self.readonly_by_rule | gated

    def forbidden_changes(self, data: dict, existing: dict | None = None) -> set[str]:
        """Fields writing *data* would change that the user may not: hidden ones
        (:meth:`hidden_changes`) and, over *existing*, read-only ones - a new
        document takes a read-only field's value, except a gated one
        (:attr:`gated_fields`) the user may not edit: only its default."""
        changed = self.hidden_changes(data, existing)
        if existing is not None:
            changed |= self.readonly_changes(data, existing)
        elif not self.is_unrestricted:
            gated = self.gated_fields - self.editable_fields
            changed |= self._past_default(gated, data)
        return changed

    def readonly_changes(self, data: dict, existing: dict) -> set[str]:
        """Read-only fields (:attr:`readonly_fields`) whose value in *data*
        differs from the stored one in *existing*."""
        return {
            field
            for field in self.readonly_fields & data.keys()
            if data[field] != existing.get(field)
        }

    def hidden_changes(self, data: dict, existing: dict | None = None) -> set[str]:
        """Hidden fields that writing *data* would change - over *existing*, or on
        a new document past the field's default (a form may send defaults back).
        The user can't set what they can't see."""
        hidden = self.hidden_fields
        if existing is None:
            return self._past_default(hidden, data)
        return {field for field in hidden & data.keys() if data[field] != existing.get(field)}

    def _past_default(self, fields: frozenset[str], data: dict) -> set[str]:
        """Of *fields*, those a new document's *data* sets past the field's
        default (empty counts as the default)."""
        changed: set[str] = set()
        for field in fields & data.keys():
            value = data[field]
            if value in (None, "", []):
                continue
            meta_field = next((f for f in self.doctype.fields if f.fieldname == field), None)
            default = getattr(meta_field, "default", None)
            if default is None or str(value) != str(default):
                changed.add(field)
        return changed

    @property
    def is_unrestricted(self) -> bool:
        """True only for the internal SYSTEM_USER identity - never for a human
        role, System Manager included (see module docstring)."""

        return self.user == SYSTEM_USER_ID

    def matching_permissions(self) -> list[DocPermission]:
        """Permission rows whose role applies to this user (own roles, or "All").

        Returns an empty list when :attr:`is_unrestricted` - callers must
        check that first and treat it as "everything allowed", not "nothing
        matched". A DocType with no permission rows at all is closed to
        everyone else - "no permissions defined" means nobody has been
        granted access yet, not "open to anyone logged in". A doctype that
        should genuinely be world-readable needs an explicit
        `{"role": "All", ...}` permission row.
        """
        if self.is_unrestricted:
            return []
        return [
            perm
            for perm in self.doctype.permissions
            if self._role_of(perm) in self.user_roles or self._role_of(perm) == "All"
        ]

    @staticmethod
    def _role_of(perm: DocPermission) -> str:
        return perm.role if hasattr(perm, "role") else ""


def _is_link(field: Any) -> bool:
    has_trait = getattr(field, "has_trait", None)
    if callable(has_trait):
        return bool(has_trait("link"))
    return getattr(field, "fieldtype", None) == "Link"
