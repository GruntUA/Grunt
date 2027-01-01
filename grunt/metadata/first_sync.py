"""The first sync of a core DocType stored before ``base`` existed.

What the site changed in it is not known, so the rules of that time apply once
more: the listed properties come from the JSON, the rest and the fields the
site added stay - unless empty here: a property the JSON got later never reached
the site. From then on there is a base and
:func:`grunt.metadata.layers.merge` decides.
"""

from pydantic import BaseModel

from grunt.metadata.doctype import DocType
from grunt.metadata.extensions import revert_properties
from grunt.metadata.field import DocField

# Top-level DocType properties the bundled core JSON always gave; anything NOT
# listed (permissions, autoname, ...) was the site's.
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

# The same for the properties of a field.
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
        "appearance",
        "on_delete",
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


def merge_core(stored: DocType, source: DocType) -> DocType:
    """*stored* with what the JSON (*source*, extensions applied) gives it."""
    merged = stored.model_copy(deep=True)
    # On the DocType's own values: other apps' properties are undone here and
    # applied again at the end.
    merged.fields = [revert_properties(f) for f in merged.fields]
    own = source.model_copy(update={"fields": [revert_properties(f) for f in source.fields]})
    merged.fields.extend(_merge_core_fields(merged, own))
    _merge_core_actions(merged, own)
    _sync_core_doctype_attrs(merged, own)
    _sync_core_field_attrs(merged, own)
    _fill_empty(merged, own, skip={"fields", "actions", "permissions"})
    by_name = {f.fieldname: f for f in own.fields}
    for field in merged.fields:
        if field.fieldname in by_name:
            _fill_empty(field, by_name[field.fieldname], skip=set())
    _sync_extension_fields(merged, source)
    _reorder_core_fields(merged, source)
    return merged


def _fill_empty[M: BaseModel](stored: M, source: M, skip: set[str]) -> None:
    """Take the properties of *source* that *stored* has at their default."""
    for attr, info in type(stored).model_fields.items():
        if attr not in skip and getattr(stored, attr) in (
            info.get_default(call_default_factory=True),
            None,
            "",
        ):
            setattr(stored, attr, getattr(source, attr))


def _merge_core_fields(active_dt: DocType, doctype: DocType) -> list[DocField]:
    """Return fields present in the bundled JSON but missing from the stored definition."""
    stored_fieldnames = {f.fieldname for f in active_dt.fields}
    return [f for f in doctype.fields if f.fieldname not in stored_fieldnames]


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


def _sync_core_doctype_attrs(active_dt: DocType, doctype: DocType) -> None:
    """Overwrite ``active_dt``'s always-synced top-level attrs from the JSON source.

    Only ``_CORE_SYNCED_DOCTYPE_ATTRS`` is touched - everything else (permissions,
    autoname, ...) is a Studio/user customization and is left as-is.
    """
    for attr in _CORE_SYNCED_DOCTYPE_ATTRS:
        json_val = getattr(doctype, attr, None)
        if json_val is not None and getattr(active_dt, attr, None) != json_val:
            setattr(active_dt, attr, json_val)


def _sync_core_field_attrs(active_dt: DocType, doctype: DocType) -> None:
    """Overwrite each stored field's always-synced attrs from its JSON counterpart.

    Only ``_CORE_SYNCED_FIELD_ATTRS`` is touched, same rationale as
    :func:`_sync_core_doctype_attrs`.
    """
    stored_fields = {f.fieldname: f for f in active_dt.fields}
    for json_field in doctype.fields:
        stored_field = stored_fields.get(json_field.fieldname)
        if stored_field is None:
            continue
        for attr in _CORE_SYNCED_FIELD_ATTRS:
            if getattr(stored_field, attr, None) != getattr(json_field, attr, None):
                setattr(stored_field, attr, getattr(json_field, attr, None))


def _sync_extension_fields(active_dt: DocType, doctype: DocType) -> None:
    """Fields installed apps add (``source_app``, merged into *doctype* by
    :func:`grunt.metadata.extensions.apply_extensions`) come from their
    extension files as a whole; one whose app no longer provides it is dropped.
    Properties they change are applied from *doctype* on top of the stored
    (maybe Studio-customised) values - :func:`merge_core` has undone the old ones.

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
            changed = {attr: getattr(source, attr) for vals in ext_base.values() for attr in vals}
            field = field.model_copy(update={**changed, "ext_base": ext_base})
        fields.append(field)
    active_dt.fields = fields


def _reorder_core_fields(active_dt: DocType, doctype: DocType) -> None:
    """Position JSON-defined fields per JSON order; locally-added fields sort last."""
    json_order = {f.fieldname: i for i, f in enumerate(doctype.fields)}
    active_dt.fields.sort(key=lambda f: json_order.get(f.fieldname, 9999))
