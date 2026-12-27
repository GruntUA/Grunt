"""DocType Registry - in-memory cache of DocType definitions with lazy loading.

Source of truth: the DocType DocType's own table (JSON column ``definition``,
see :mod:`grunt.metadata.store`).

Startup behaviour
* Core/system DocTypes are loaded eagerly (they need table sync on first run).
* User-created DocTypes are **lazy-loaded**: only their names are fetched at
  startup; the full definition is loaded from the DB the first time
  ``get(name)`` is called for that DocType.

This keeps startup fast regardless of how many DocTypes an application has.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable

from fastapi import HTTPException, status
from sqlalchemy import MetaData, UniqueConstraint
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from grunt.cache import bus
from grunt.db.dialects import Dialect, dialect_for
from grunt.i18n import _
from grunt.local import _session_ctx
from grunt.log import log
from grunt.metadata import permission_layers, store
from grunt.metadata.compiler import (
    CHILD_COLUMNS,
    STANDARD_COLUMNS,
    SYSTEM_COLUMNS,
    build_table,
    invalidate_table_cache,
    sync_table,
)
from grunt.metadata.doctype import DocType
from grunt.metadata.extensions import revert_properties
from grunt.metadata.field import DocField
from grunt.metadata.permission import has_old_permission_flags
from grunt.site.manager import site_cache_key, site_manager
lazy from grunt.document.meta import Meta

_FIELDNAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_MAX_FIELDNAME_LEN = 64

# Top-level DocType properties that _inject_core() always overwrites from the
# bundled core JSON on every load. Anything NOT listed here (permissions,
# autoname, ...) is treated as a Studio/user
# customization: the JSON only seeds it on first run and never touches it again.
# Adding a new core-authoritative property to DocType? Add it here too.
_CORE_SYNCED_DOCTYPE_ATTRS = frozenset(
    {
        "is_child",
        "is_singleton",
        "storage",
        "is_tree",
        "is_log",
        "in_global_search",
        "track_seen",
        "track_views",
        "track_activity",
        "hide_from_activity_feed",
        "public_attachments",
        "force_private_attachments",
        "is_signable",
        "standard_records",
        "access_from",
        "access_from_write",
        "access_from_roles",
        "access_from_doctype",
        "access_from_fields",
        "masked_fields",
        "quick_entry",
        "show_preview_popup",
        "has_web_view",
        "allow_guest_to_view",
        "index_web_pages_for_search",
        "web_route",
        "is_published_field",
        "beta",
        "deprecated",
        "title_field",
        "description",
        "tree_parent_field",
        "tree_title_field",
        "tree_as_of_date_field",
        "tree_sort_by",
        "tree_sort_order",
        "shares_cover_subtree",
        "search_fields",
        "label",
        "module",
        "app",
        # Physical schema the core relies on for speed - not a customization.
        "indexes",
        "unique_together",
    }
)

# Per-field properties that _inject_core() always overwrites from the bundled
# core JSON - same rationale as _CORE_SYNCED_DOCTYPE_ATTRS, at field level.
_CORE_SYNCED_FIELD_ATTRS = frozenset(
    {
        "fieldtype",
        "secret",
        "options",
        "options_source",
        "label",
        "default",
        "read_only",
        "required",
        "hidden",
        "in_list_view",
        "in_filter",
        "in_preview",
        "description",
        "depends_on",
        "bold",
        "in_quick_entry",
        "in_quick_filter",
        "quick_filter_mode",
        "is_virtual",
        "read_formula",
        "validator",
        "tab_component",
        "collapsible",
        "icon",
        "placeholder",
        "index",
        "no_history",
    }
)


#: ``(session, doctype, previous)`` after a DocType update is stored and its table
#: synced; *previous* - the definition before (``None`` if it wasn't loaded).
DocTypeUpdated = Callable[[AsyncSession, DocType, DocType | None], Awaitable[None]]
_on_updated: list[DocTypeUpdated] = []


def on_doctype_updated(handler: DocTypeUpdated) -> DocTypeUpdated:
    """Run *handler* after every DocType update (decorator) - how the layers
    above react (the search index) without the registry knowing them."""
    _on_updated.append(handler)
    return handler


class DocTypeRegistry:
    """Singleton registry with lazy loading for user-created DocTypes."""

    def __init__(self) -> None:
        self._doctypes: dict[str, DocType] = {}
        # Names that exist in the DB but whose definitions are not yet loaded.
        self._known_names: set[str] = set()

        # O(1) case-insensitive lookup indices.
        # Maps name.lower() -> canonical name.  Updated by every write method.
        self._lower_index: dict[str, str] = {}  # for loaded _doctypes
        self._known_lower: dict[str, str] = {}  # for lazy _known_names
        # Concurrent list_all() callers (e.g. several requests right after
        # boot) wait for one load instead of each re-reading every row.
        self._list_all_lock = asyncio.Lock()

    # Index helpers

    def _index_add(self, name: str) -> None:
        """Add *name* to the loaded-doctype index."""
        self._lower_index[name.lower()] = name

    def _index_remove(self, name: str) -> None:
        """Remove *name* from the loaded-doctype index (if present)."""
        self._lower_index.pop(name.lower(), None)

    def _known_index_add(self, name: str) -> None:
        self._known_lower[name.lower()] = name

    def _known_index_remove(self, name: str) -> None:
        self._known_lower.pop(name.lower(), None)

    def clear_cache(self) -> None:
        """Clear in-memory DocType definitions so they are re-fetched from the DB.

        All currently loaded DocType names (including core DocTypes) are moved
        to ``_known_names`` before clearing ``_doctypes``, so the lazy-load path
        in :meth:`get` can still find them on the next access without a server
        restart.
        """
        # Promote every loaded DocType name to the lazy-known set so _lazy_load
        # can re-fetch its definition from the DB on the next request.
        for name in self._doctypes:
            self._known_names.add(name)
            self._known_lower[name.lower()] = name

        self._doctypes.clear()
        self._lower_index.clear()
        log.info("registry.cache_cleared")

    def reset(self) -> None:
        """Discard ALL in-memory state - loaded DocTypes and the known-names
        index alike.

        Test-harness use only: unlike :meth:`clear_cache` (which demotes
        loaded DocTypes to "known, reload from DB on next :meth:`get`"),
        fixtures that repopulate the registry directly (bypassing the DB -
        parsing JSON files straight into ``_doctypes``) need every index
        wiped, not demoted, or a name reused across tests can resolve
        through a stale ``_lower_index``/``_known_lower`` entry left over
        from a previous test's state.
        """
        self._doctypes.clear()
        self._known_names.clear()
        self._lower_index.clear()
        self._known_lower.clear()

    def forget(self, name: str, *, deleted: bool = False) -> None:
        """Drop the cached definition of *name* so the next :meth:`get`
        re-reads it from the DB - another process changed (or deleted) it."""
        self._doctypes.pop(name, None)
        self._index_remove(name)
        if deleted:
            self._known_names.discard(name)
            self._known_index_remove(name)
        else:
            self._known_names.add(name)
            self._known_index_add(name)
        invalidate_table_cache(name)

    # Read

    async def prefetch_names(self, session: AsyncSession) -> None:
        """Record names of ALL DocTypes (core and user-created alike) without
        loading their data.

        Call this at startup instead of :meth:`load_all`. Full definitions -
        core or user - are loaded lazily from the DocType table on first
        :meth:`get`. Schema/definition merging from bundled core JSON only
        happens via ``grunt migrate``, which persists the merged result
        into the DocType table so the server never needs to touch the
        JSON files at runtime.

        Swallows a missing/not-yet-migrated DocType table so a
        brand-new site can still boot before its first ``grunt migrate``.
        A locked database is raised, not swallowed: taken for a missing
        table, it left the process running with no DocTypes at all.
        """
        try:
            all_names = await store.names(session)
        except Exception as exc:
            if dialect_for(session).is_locked(exc):
                raise
            log.info("registry.prefetch_names_table_missing", hint="run `grunt migrate` first")
            all_names = set()
        self._known_names = all_names - set(self._doctypes)
        # Rebuild the known-names index in one pass
        self._known_lower = {n.lower(): n for n in self._known_names}
        log.debug(
            "registry.names_prefetched",
            core=len(self._doctypes),
            lazy=len(self._known_names),
        )

    async def load_all(self, session: AsyncSession) -> None:
        """Eagerly load ALL user-created DocTypes into memory.

        Used by CLI commands and migration tooling that need the full registry
        available synchronously. For the web server, prefer
        :meth:`prefetch_names` + lazy loading via :meth:`get`.
        """
        for definition in await store.all_definitions(session):
            if definition.get("name") in self._doctypes:
                continue  # already loaded (core doctype)
            try:
                dt = DocType.model_validate(definition)
                # Mirrors _lazy_load: a stale cached Table (compiler.py's
                # _TABLE_CACHE) would keep excluding columns for fields added
                # since it was built - e.g. after the hot-reload middleware's
                # clear_cache() + list_all() picks up a schema change made by
                # `grunt migrate` in another process, reads would silently
                # keep missing the new column until a full restart.
                invalidate_table_cache(dt.name)
                self._doctypes[dt.name] = dt
                self._index_add(dt.name)
                self._known_names.discard(dt.name)
                self._known_index_remove(dt.name)
            except Exception:
                log.warning("registry.skip_invalid", name=definition.get("name"))
        log.info("registry.loaded", count=len(self._doctypes))

    async def _lazy_load(self, name: str) -> DocType | None:
        """Load a single DocType from the DB and cache it.

        Prefers the ambient request/test session (whatever ``user_context()``
        currently has bound) over site_manager's own per-site session.
        site_manager resolves "the current site" via a process-global fallback
        (``sites/currentsite.txt`` when no ContextVar is set) - correct for a
        real, single-site request, but wrong the moment more than one site's
        database is reachable from the same process (e.g. a dev box that also
        runs the test suite): an ambient session already means "this call is
        happening against a specific, known database", so reuse it instead of
        letting site_manager guess. Only falls back to site_manager when
        nothing is bound - background tasks/schedulers with their own raw
        session still work exactly as before.
        """
        active_session = _session_ctx.get()
        if active_session is not None:
            definition = await store.get_definition(active_session, name)
        else:
            # Fail closed on ANY failure in this path - not just resolving
            # site_name/maker, but opening the connection and running the
            # query too (engine creation is lazy, so a nonexistent/misconfigured
            # site only fails once actually connected). A background task
            # with no ambient session must return None, never crash, on a
            # bad site resolution.
            try:
                site_name = site_manager.get_active_site()
                maker = site_manager.get_session_maker(site_name)
                async with maker() as session:
                    definition = await store.get_definition(session, name)
            except Exception:
                return None

        if definition is None:
            return None

        try:
            dt = DocType.model_validate(definition)
        except Exception:
            log.warning("registry.lazy_load_invalid", name=name)
            return None

        invalidate_table_cache(dt.name)
        self._doctypes[dt.name] = dt
        self._index_add(dt.name)
        self._known_names.discard(dt.name)
        self._known_index_remove(dt.name)
        log.debug("registry.lazy_loaded", name=dt.name)
        return dt

    async def get(self, name: str) -> DocType:
        """Return a DocType by name, lazy-loading from DB if necessary.

        Lookup order (all O(1)):
        1. Exact match in loaded doctypes.
        2. Case-insensitive match in loaded doctypes via ``_lower_index``.
        3. Case-insensitive match in lazy ``_known_names`` via ``_known_lower``,
           then load from DB.

        Deliberately no singular/plural guessing - a DocType is matched by its
        real name only, never by a heuristically inferred one.
        """
        # 1. Exact match - O(1)
        dt = self._doctypes.get(name)
        if dt is not None:
            return dt

        name_lower = name.lower()

        # 2. Case-insensitive match against loaded doctypes - O(1)
        canonical = self._lower_index.get(name_lower)
        if canonical:
            cached = self._doctypes.get(canonical)
            if cached is not None:
                return cached
            # Stale index entry (points at a name no longer in _doctypes) -
            # self-heal rather than KeyError, and fall through to lazy-load.
            self._index_remove(canonical)

        # 3. Resolve against lazy known-names index - O(1)
        candidate = name if name in self._known_names else self._known_lower.get(name_lower)

        if candidate:
            dt = await self._lazy_load(candidate)
            if dt is not None:
                return dt

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_("DocType “%(doctype)s” not found") % {"doctype": name},
        )

    async def get_meta(self, name: str) -> Meta | None:
        """Return the :class:`~grunt.document.meta.Meta` wrapper for *name*, or
        ``None`` if *name* isn't a registered DocType.

        The canonical, Frappe-``get_meta``-style accessor for callers that want
        field lookups, cached derived properties (``table``, ``get_valid_columns``,
        ...), or any other metadata query. Use :meth:`get` instead only when the
        raw pydantic :class:`DocType` model itself is required (compiling,
        syncing, editing the definition) - it still raises ``404`` on a miss.

        Unlike :meth:`get`, a missing DocType is not exceptional here - callers
        that need the old "404 if missing" behaviour raise it themselves after
        a ``None`` check, so the choice is explicit at each call site instead of
        implicit in this shared accessor.
        """

        try:
            dt = await self.get(name)
        except HTTPException:
            return None
        return Meta(dt)

    async def get_or_none(self, name: str) -> DocType | None:
        """Like :meth:`get`, but returns ``None`` instead of raising 404.

        For call sites that need an existence check or an optional lookup
        without eagerly assuming the DocType is already in memory (core
        DocTypes are no longer guaranteed to be warm at boot - see
        :meth:`prefetch_names`).
        """
        try:
            return await self.get(name)
        except HTTPException:
            return None

    async def list_all(self) -> list[DocType]:
        """Return all registered DocTypes, loading any that are still lazy."""
        if self._known_names:
            async with self._list_all_lock:
                if self._known_names:  # another caller may have loaded them meanwhile
                    await self._load_lazy()

        return list(self._doctypes.values())

    async def _load_lazy(self) -> None:
        """Load the remaining lazy DocTypes of the active site.

        Like :meth:`_lazy_load`, prefers the ambient session: a second
        connection would wait for the caller's own write lock on SQLite
        (``BEGIN IMMEDIATE``) - after a write in the same request ``list_all``
        stalled for the busy timeout and returned a partial registry.
        """
        try:
            active_session = _session_ctx.get()
            if active_session is not None:
                await self.load_all(active_session)
                return
            site_name = site_manager.get_active_site()
            maker = site_manager.get_session_maker(site_name)
            async with maker() as session:
                await self.load_all(session)
        except Exception as exc:
            log.warning("registry.list_all_lazy_failed", error=str(exc))

    # Write

    @staticmethod
    def _merge_core_fields(active_dt: DocType, doctype: DocType) -> list[DocField]:
        """Return fields present in the bundled JSON but missing from the stored definition."""
        stored_fieldnames = {f.fieldname for f in active_dt.fields}
        return [f for f in doctype.fields if f.fieldname not in stored_fieldnames]

    @staticmethod
    def _merge_core_actions(active_dt: DocType, doctype: DocType) -> list[str]:
        """Append JSON action bindings missing from the stored definition.

        Matched by ``action`` key: stored rows (Studio overrides of label, variant,
        condition, ``hidden``) are left as-is, so a binding an admin doesn't want
        should be hidden rather than deleted - a deleted one comes back here.
        """
        stored = {a.action for a in active_dt.actions}
        new = [a for a in doctype.actions if a.action and a.action not in stored]
        active_dt.actions.extend(a.model_copy() for a in new)
        return [a.action for a in new]

    @staticmethod
    def _sync_core_doctype_attrs(active_dt: DocType, doctype: DocType) -> None:
        """Overwrite ``active_dt``'s always-synced top-level attrs from the JSON source.

        Only ``_CORE_SYNCED_DOCTYPE_ATTRS`` is touched - everything else (permissions,
        autoname, ...) is a Studio/user customization and is left as-is.
        """
        for attr in _CORE_SYNCED_DOCTYPE_ATTRS:
            json_val = getattr(doctype, attr, None)
            if json_val is not None and getattr(active_dt, attr, None) != json_val:
                setattr(active_dt, attr, json_val)

    @staticmethod
    def _sync_core_field_attrs(active_dt: DocType, doctype: DocType) -> None:
        """Overwrite each stored field's always-synced attrs from its JSON counterpart.

        Only ``_CORE_SYNCED_FIELD_ATTRS`` is touched, same rationale as
        :meth:`_sync_core_doctype_attrs`.
        """
        stored_fields = {f.fieldname: f for f in active_dt.fields}
        for json_field in doctype.fields:
            stored_field = stored_fields.get(json_field.fieldname)
            if stored_field is None:
                continue
            for attr in _CORE_SYNCED_FIELD_ATTRS:
                if getattr(stored_field, attr, None) != getattr(json_field, attr, None):
                    setattr(stored_field, attr, getattr(json_field, attr, None))

    @staticmethod
    def _keep_source_app(doctype: DocType, previous: DocType | None) -> None:
        """A field that came from another app's ``doctype_ext/`` stays marked so
        when an editor (Studio) sends it back without ``source_app`` /
        ``ext_base`` - otherwise the next export would write it (or the values
        another app's properties set) into this DocType's own JSON. An explicit
        ``source_app: null`` (Studio's "Belongs to app" set back) is not restored."""
        if previous is None:
            return
        before = {f.fieldname: f for f in previous.fields}
        for field in doctype.fields:
            old = before.get(field.fieldname)
            if old is None:
                continue
            if "source_app" not in field.model_fields_set and old.source_app:
                field.source_app = old.source_app
            if field.ext_base is None and old.ext_base:
                # Only while the field still has the values those properties set -
                # changed back (an app's uninstall), the change is gone indeed.
                kept = {
                    app: vals
                    for app, vals in old.ext_base.items()
                    if all(getattr(field, a) == getattr(old, a) for a in vals)
                }
                field.ext_base = kept or None

    @staticmethod
    def _sync_extension_fields(active_dt: DocType, doctype: DocType) -> None:
        """Fields installed apps add (``source_app``, merged into *doctype* by
        :func:`grunt.metadata.extensions.apply_extensions`) come from their
        extension files as a whole; one whose app no longer provides it is dropped.
        Properties they change are applied from *doctype* on top of the stored
        (maybe Studio-customised) values - :meth:`_inject_core` has undone the old ones.

        Studio-added fields have no ``source_app`` and stay, like any local field.
        """
        merged = {f.fieldname: f for f in doctype.fields}
        fields = []
        for field in active_dt.fields:
            source = merged.get(field.fieldname)
            if source is not None and source.source_app:
                fields.append(source.model_copy())
                continue
            if field.source_app:
                continue
            if source is not None and source.ext_base:
                ext_base = {
                    app: {attr: getattr(field, attr) for attr in vals}
                    for app, vals in source.ext_base.items()
                }
                changed = {
                    attr: getattr(source, attr) for vals in ext_base.values() for attr in vals
                }
                field = field.model_copy(update={**changed, "ext_base": ext_base})
            fields.append(field)
        active_dt.fields = fields

    @staticmethod
    def _sync_core_permissions(active_dt: DocType, doctype: DocType) -> None:
        """Take a core DocType's JSON `permissions` unless the site changed
        them - the site layer (:mod:`grunt.metadata.permission_layers`), the
        same rule app DocTypes follow on `grunt migrate`."""
        before = permission_layers.dump(active_dt.permissions)
        rules = permission_layers.take_json_rules(active_dt, doctype.permissions)
        permission_layers.apply(active_dt, rules)
        dropped = permission_layers.drop_missing_fields(active_dt)
        if dropped:
            log.warning(
                "registry.core_permissions_fields_dropped", name=doctype.name, fields=dropped
            )
        if rules.kept_site_rules and rules.permissions_outdated:
            log.warning(
                "registry.core_permissions_drifted",
                name=doctype.name,
                hint="the site changed these rules and the JSON changed too - "
                "review them on the DocType form",
            )
        elif permission_layers.dump(active_dt.permissions) != before:
            log.info("registry.core_permissions_updated", name=doctype.name)

    @staticmethod
    def _reorder_core_fields(active_dt: DocType, doctype: DocType) -> None:
        """Position JSON-defined fields per JSON order; locally-added fields sort last."""
        json_order = {f.fieldname: i for i, f in enumerate(doctype.fields)}
        active_dt.fields.sort(key=lambda f: json_order.get(f.fieldname, 9999))

    async def _inject_core(
        self,
        doctype: DocType,
        session: AsyncSession,
        sync_db: bool = False,
    ) -> None:
        """Register a core DocType from JSON.

        Loads the definition into the registry. If sync_db is True, keeps
        the DocType table up to date (seeding on first run, merging new fields
        on upgrades). If False, only merges new fields in memory.
        """
        existing = await store.get_definition(session, doctype.name)
        written = False

        if existing:
            # Load the stored definition (preserves Studio customisations).
            if has_old_permission_flags(existing):
                # Not invalid - not migrated yet (migration 0021). Falling back
                # to the JSON would drop the site's Studio customisations.
                raise RuntimeError(
                    f"DocType {doctype.name!r} is stored with old permission flags: "
                    "run `grunt migrate` with Alembic (revision 0021) first"
                )
            try:
                active_dt = DocType.model_validate(existing)
            except Exception:
                # Stored data is invalid - fall back to JSON and repair.
                log.warning(
                    "registry.core_stored_invalid",
                    name=doctype.name,
                    action="falling_back_to_json",
                )
                active_dt = doctype
                if sync_db:
                    await store.update_doctype(session, doctype)
                    written = True
            else:
                stored_state = active_dt.model_dump(mode="json")

                self._sync_core_permissions(active_dt, doctype)

                # Merge logic - on the DocType's own values: other apps'
                # properties are undone here and applied again at the end.
                active_dt.fields = [revert_properties(f) for f in active_dt.fields]
                merged, doctype = (
                    doctype,
                    doctype.model_copy(
                        update={"fields": [revert_properties(f) for f in doctype.fields]}
                    ),
                )
                new_fields = self._merge_core_fields(active_dt, doctype)
                if new_fields:
                    active_dt.fields.extend(new_fields)
                    if sync_db:
                        log.info(
                            "registry.core_fields_merged",
                            name=doctype.name,
                            added=[f.fieldname for f in new_fields],
                        )

                new_actions = self._merge_core_actions(active_dt, doctype)
                if new_actions and sync_db:
                    log.info("registry.core_actions_merged", name=doctype.name, added=new_actions)

                self._sync_core_doctype_attrs(active_dt, doctype)
                self._sync_core_field_attrs(active_dt, doctype)
                self._sync_extension_fields(active_dt, merged)
                self._reorder_core_fields(active_dt, merged)

                # Unchanged against the stored row - nothing to write.
                if sync_db and active_dt.model_dump(mode="json") != stored_state:
                    await store.update_doctype(session, active_dt)
                    await session.flush()
                    written = True
        else:
            # First run: seed from the bundled JSON file.
            active_dt = doctype
            active_dt.permissions_base = list(doctype.permissions)
            if sync_db:
                await store.insert_doctype(session, doctype)
                await session.flush()
                written = True

        self._doctypes[active_dt.name] = active_dt
        self._index_add(active_dt.name)
        if written:
            log.info("registry.core_injected", name=active_dt.name)
        else:
            log.debug("registry.core_loaded", name=active_dt.name)

    async def register(
        self,
        doctype: DocType,
        session: AsyncSession,
        async_engine: AsyncEngine,
    ) -> None:
        """Validate, persist, sync table, and cache a new DocType."""
        self._validate_new(doctype)
        self._validate_index_keys(doctype, dialect_for(async_engine))
        if doctype.permissions_base is None:
            doctype.permissions_base = list(doctype.permissions)

        # Registry may be partially lazy-loaded; always re-check DB uniqueness.
        if await store.exists(session, doctype.name):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_("DocType “%(doctype)s” already exists") % {"doctype": doctype.name},
            )

        # Persist to DB
        try:
            await store.insert_doctype(session, doctype)
            await session.flush()
        except IntegrityError as exc:
            # DB-level fallback for race conditions / stale cache.
            violation = dialect_for(session).integrity_violation(exc)
            table = store.meta_table()
            if (
                violation
                and violation.kind == "unique"
                and violation.columns_in(table) == ("name",)
                and violation.table in (None, table.name)
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=_("DocType “%(doctype)s” already exists") % {"doctype": doctype.name},
                ) from exc
            raise

        # Create / update physical table (pass session to avoid SQLite locking)
        await sync_table(doctype, async_engine, session=session)

        # Cache
        self._doctypes[doctype.name] = doctype
        self._index_add(doctype.name)
        self._known_names.discard(doctype.name)
        self._known_index_remove(doctype.name)
        bus.publish(_CHANGED, name=doctype.name)
        log.info("registry.registered", name=doctype.name)

    async def update(
        self,
        doctype: DocType,
        session: AsyncSession,
        async_engine: AsyncEngine,
        *,
        sync: bool = False,
    ) -> None:
        """Update an existing DocType, re-sync its table, refresh cache.

        *sync* - the definition comes from the app's / core's JSON
        (``grunt migrate``): its ``permissions_base`` / ``permissions_outdated``
        are taken as given. Otherwise (a desk or API save) they stay the stored
        ones (:mod:`grunt.metadata.permission_layers`)."""
        if doctype.name not in self._doctypes:
            # DocType may be known but not yet lazy-loaded - check DB before failing.
            if not await store.exists(session, doctype.name):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=_("DocType “%(doctype)s” not found") % {"doctype": doctype.name},
                )
            await self._lazy_load(doctype.name)
        self._validate_fields(doctype)
        self._validate_index_keys(doctype, dialect_for(async_engine))
        previous = self._doctypes.get(doctype.name)
        self._keep_source_app(doctype, previous)
        if previous is not None and not sync:
            # The baseline is the server's: only a sync sets it, never a client
            # (a stale one sent back would make the site's rules look unchanged).
            doctype.permissions_base = previous.permissions_base
            if permission_layers.dump(doctype.permissions) != permission_layers.dump(
                previous.permissions
            ):
                doctype.permissions_outdated = False  # rules saved by hand: reviewed
            else:
                doctype.permissions_outdated = previous.permissions_outdated
        if doctype.permissions_base is not None and permission_layers.dump(
            doctype.permissions
        ) == permission_layers.dump(doctype.permissions_base):
            doctype.permissions_outdated = False  # the app's rules: nothing to review

        await store.update_doctype(session, doctype)
        await session.flush()

        # Invalidate the table cache BEFORE sync so compile_doctype_to_table() rebuilds
        # the Table with the new column list when sync_table calls it internally.
        invalidate_table_cache(doctype.name)
        await sync_table(doctype, async_engine, session=session)
        for handler in _on_updated:
            await handler(session, doctype, previous)
        self._doctypes[doctype.name] = doctype
        self._index_add(doctype.name)
        bus.publish(_CHANGED, name=doctype.name)
        log.info("registry.updated", name=doctype.name)

    async def delete(self, name: str, session: AsyncSession) -> None:
        """Remove DocType from registry and DB. Physical table is NOT dropped."""
        if name not in self._doctypes:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=_("DocType “%(doctype)s” not found") % {"doctype": name},
            )
        await store.delete_doctype(session, name)
        await session.flush()
        self._doctypes.pop(name, None)
        self._index_remove(name)
        self._known_names.discard(name)
        self._known_index_remove(name)
        invalidate_table_cache(name)
        bus.publish(_CHANGED, name=name, deleted=True)
        log.info("registry.deleted", name=name)

    # Validation helpers

    @staticmethod
    def _validate_permission_fields(doctype: DocType) -> None:
        known = {f.fieldname for f in doctype.fields} | set(STANDARD_COLUMNS)
        for perm in doctype.permissions:
            unknown = [
                n
                for n in (*perm.hidden_fields, *perm.readonly_fields, *perm.editable_fields)
                if n not in known
            ]
            if unknown:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_("Permission for “%(role)s” names unknown fields: %(fields)s")
                    % {"role": perm.role, "fields": ", ".join(unknown)},
                )

    def _validate_new(self, doctype: DocType) -> None:
        """Ensure name is unique and fields are valid."""
        if doctype.name in self._doctypes:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_("DocType “%(doctype)s” already exists") % {"doctype": doctype.name},
            )
        self._validate_fields(doctype)

    @staticmethod
    def _validate_unique_together(doctype: DocType) -> None:
        """Each ``unique_together`` entry names two or more distinct stored
        fields - a child table may add its ``parent_*`` columns. A misspelt
        field would leave the constraint out without a word."""
        allowed = {
            f.fieldname
            for f in doctype.fields
            if f.is_physical and f.fieldname not in SYSTEM_COLUMNS
        }
        if doctype.is_child:
            allowed |= {c for c in CHILD_COLUMNS if c.startswith("parent_")}
        for entry in doctype.unique_together:
            if len(entry) < 2 or len(set(entry)) != len(entry):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_(
                        "Unique together %(fields)s in DocType “%(name)s” needs two or more "
                        "different fields - a single field uses its own “Unique”"
                    )
                    % {"fields": entry, "name": doctype.name},
                )
            if unknown := [f for f in entry if f not in allowed]:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_("Unique together in DocType “%(name)s”: no stored field %(fields)s")
                    % {"fields": ", ".join(unknown), "name": doctype.name},
                )

    @staticmethod
    def _validate_index_fields(doctype: DocType) -> None:
        """``unique`` / ``index`` only on a stored field, each ``indexes`` entry
        naming columns the table has - else building the table fails."""
        for f in doctype.fields:
            if (f.unique or f.index) and not f.is_physical and f.fieldname not in SYSTEM_COLUMNS:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_(
                        "Field “%(field)s” of DocType “%(name)s” stores no value - it "
                        "cannot be “Unique” or “Index”"
                    )
                    % {"field": f.fieldname, "name": doctype.name},
                )
        # The columns build_table makes: a field named like a system column is skipped
        columns = {
            f.fieldname
            for f in doctype.fields
            if f.is_physical and f.fieldname not in SYSTEM_COLUMNS
        } | set(STANDARD_COLUMNS)
        if doctype.is_child:
            columns |= set(CHILD_COLUMNS)
        elif doctype.track_seen:
            columns.add("_seen")
        for entry in doctype.indexes:
            if not entry:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_("An index in DocType “%(name)s” names no fields")
                    % {"name": doctype.name},
                )
            if unknown := [c for c in entry if c not in columns]:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_("Index %(fields)s in DocType “%(name)s”: no stored field %(unknown)s")
                    % {"fields": entry, "name": doctype.name, "unknown": ", ".join(unknown)},
                )

    @staticmethod
    def _validate_index_keys(doctype: DocType, dialect: Dialect) -> None:
        """Each index of *doctype*'s table fits a key of *dialect* - unique and
        indexed fields, ``indexes``, ``unique_together`` and the indexes the
        table gets by itself. On MySQL: no long text or JSON, at most 3072
        bytes. Otherwise the schema sync would fail with a bare database error."""
        if not doctype.has_table:
            return
        table = build_table(doctype, MetaData())
        keys = [list(ix.columns) for ix in table.indexes]
        keys += [list(c.columns) for c in table.constraints if isinstance(c, UniqueConstraint)]
        limit = dialect.max_key_bytes
        for columns in keys:
            fields = ", ".join(c.name for c in columns)
            if bad := dialect.unindexable(columns):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_(
                        "DocType “%(name)s”: this database cannot index %(fields)s (long "
                        "text or JSON) - take it out of “Unique”, “Index”, indexes and "
                        "unique together"
                    )
                    % {"fields": ", ".join(bad), "name": doctype.name},
                )
            if limit is not None and (size := dialect.key_bytes(columns)) > limit:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_(
                        "An index on %(fields)s in DocType “%(name)s” needs a key of "
                        "%(size)s bytes - this database allows %(limit)s. Lower the “Max "
                        "Length” of its text fields."
                    )
                    % {"fields": fields, "name": doctype.name, "size": size, "limit": limit},
                )

    @staticmethod
    def _validate_fields(doctype: DocType) -> None:
        """Check for duplicate, invalid, or oversized fieldnames - and that the
        fields permission rows hide or make read-only exist: a misspelt one
        would leave the real field open without a word."""
        DocTypeRegistry._validate_permission_fields(doctype)
        DocTypeRegistry._validate_unique_together(doctype)
        DocTypeRegistry._validate_index_fields(doctype)
        seen: set[str] = set()
        for f in doctype.fields:
            if f.fieldname in seen:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_("Duplicate fieldname '%(fieldname)s' in DocType '%(name)s'")
                    % {"fieldname": f.fieldname, "name": doctype.name},
                )
            seen.add(f.fieldname)

            if not _FIELDNAME_RE.match(f.fieldname):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=(
                        _(
                            "Invalid fieldname '%(fieldname)s': "
                            "must start with a-z and contain only a-z, 0-9, _"
                        )
                        % {"fieldname": f.fieldname}
                    ),
                )
            if len(f.fieldname) > _MAX_FIELDNAME_LEN:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=_("Fieldname '%(fieldname)s' exceeds %(max)s characters")
                    % {"fieldname": f.fieldname, "max": _MAX_FIELDNAME_LEN},
                )


# Per-site resolution
#
# One process can serve multiple sites (tenants), selected per-request via
# the ``current_site`` ContextVar (set by SiteContextMiddleware from the Host
# header). A DocType registry must never be shared across sites - the same
# name can mean a different definition per site. Instead of threading a site
# argument through every one of the ~70 call sites that do
# ``doctype_registry.get(...)``/``.list_all()``/``._doctypes...``, resolve
# the *instance* transparently through a proxy, keyed off the same
# ``current_site`` mechanism already used everywhere else (SiteManager's
# engines/session makers).

_registries: dict[str, DocTypeRegistry] = {}


def _forget_changed(name: str, deleted: bool = False) -> None:
    get_registry().forget(name, deleted=deleted)


# A DocType created, edited or deleted in another process (grunt.cache.bus).
_CHANGED = "registry.doctype_changed"
bus.subscribe(_CHANGED, _forget_changed)


def get_registry(site: str | None = None) -> DocTypeRegistry:
    """Return the DocTypeRegistry for *site* (or the ambient current site).

    Created lazily and cached, mirroring ``SiteManager.get_engine()``.
    """
    key = site or site_cache_key()
    reg = _registries.get(key)
    if reg is None:
        reg = DocTypeRegistry()
        _registries[key] = reg
    return reg


class _DocTypeRegistryProxy:
    """Forwards every attribute access to the current site's DocTypeRegistry.

    Keeps ``doctype_registry`` importable exactly as before at every existing
    call site - ``doctype_registry.get(...)``, ``.list_all()``, even direct
    ``._doctypes.clear()``/``[name] = x`` - while resolving which per-site
    instance backs the call freshly on every access.

    ``__delattr__`` forwards too, for the same reason ``__setattr__`` does:
    ``unittest.mock.patch("...doctype_registry.get", ...)`` and
    ``monkeypatch.setattr(doctype_registry, "get", ...)`` set the patch via
    ``setattr`` (forwarded onto the real registry instance, shadowing its
    class method) but decide at teardown - based on whether "get" was ever in
    *this proxy's own* ``__dict__``, which it never is - to restore via
    ``delattr`` rather than ``setattr``.

    That teardown may run under another site than the patch did (a fixture
    that switched or reset the site context was torn down first), so an
    attribute set through the proxy is deleted from a registry it was set on,
    not blindly from the current one: otherwise the delete misses (an
    ``AttributeError`` at teardown) and the patch stays on the patched
    registry for the rest of the process.

    The proxy keeps, per name, every registry still holding a value set
    through it, so patches of one name on several sites are undone in any
    order: the delete goes to the current registry when that one holds the
    name, else to the most recently set registry that still does.
    """

    def __init__(self) -> None:
        # Attribute name -> registries holding a value set through the proxy,
        # oldest first, each once.
        object.__setattr__(self, "_set_on", {})

    def __getattr__(self, item):
        return getattr(get_registry(), item)

    def __delattr__(self, item):
        current = get_registry()
        held = [r for r in self._set_on.pop(item, ()) if item in vars(r)]
        target = current if not held or any(r is current for r in held) else held[-1]
        if rest := [r for r in held if r is not target]:
            self._set_on[item] = rest
        delattr(target, item)

    def __setattr__(self, item, value):
        reg = get_registry()
        setattr(reg, item, value)
        held = [r for r in self._set_on.get(item, ()) if r is not reg]
        self._set_on[item] = [*held, reg]

    def __repr__(self) -> str:
        return f"<doctype_registry proxy -> {get_registry()!r}>"


doctype_registry = _DocTypeRegistryProxy()
