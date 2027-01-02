"""DocType - the central metadata model of the Grunt framework.

A DocType describes a data structure (fields, views, workflow, permissions)
and is the single source of truth for DB tables, REST API and UI forms.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from grunt.metadata.field import DocField
from grunt.metadata.permission import DocPermission

# Workflow sub-models


class WorkflowState(BaseModel):
    """Runtime shape of a ``WorkflowState`` child row, as read off a ``Workflow`` document."""

    state: str  # value stored in the target document's state field
    label: str = ""
    color: str = "gray"  # gray, blue, green, yellow, orange, red
    is_initial: bool = False
    is_final: bool = False
    # Roles that may edit/delete the document while it is in this state
    # (workflow actions are not affected); empty - anyone with write permission.
    edit_roles: list[str] = []
    # On entering this state, `update_value` is written into `update_field`.
    update_field: str | None = None
    update_value: str | None = None
    # Shown above the form while the document is in this state (e.g. "Awaiting
    # moderation - editing is locked").
    message: str = ""

    @model_validator(mode="before")
    @classmethod
    def _split_csv_lists(cls, data: Any) -> Any:
        return _split_csv(data, ("edit_roles",))


class WorkflowTransition(BaseModel):
    """Runtime shape of a ``WorkflowTransition`` child row, as read off a ``Workflow`` document."""

    from_state: str
    to_state: str
    action: str  # button label
    allowed_roles: list[str] = []
    condition: str | None = None  # Python expression
    # Fieldnames on the target DocType to collect in a dialog before applying
    # this transition (e.g. an execution note for a "mark as done" action).
    # When set, `condition` (if any) is checked against the *merged* values
    # at apply time instead of gating the button's visibility.
    prompt_fields: list[str] = []
    # Ask for a comment (added to the document's comments and the notification).
    require_comment: bool = False
    # Not a button: applied when a user allowed this transition edits the
    # document in `from_state` (e.g. an edited published page goes back to review).
    on_edit: bool = False
    # The document's author (``owner``) may not take it - no approving your own.
    deny_self_approval: bool = False
    # Ask "Are you sure?" before applying (archiving, rejecting...).
    confirm: bool = False
    # Several approvers (grunt.workflow.approvals): a path from the document to
    # their users ("approvers.user", "manager.user_id"); empty - role holders.
    approvers_field: str | None = None
    # How many must approve before the state changes; 0 - all of approvers_field.
    approvals_needed: int = 0
    # Refuses the document: one person is enough, the decision is "Rejected".
    is_rejection: bool = False
    # Notifications: Notification rules on the event "on_transition"
    # (grunt.notification.rules), not fields of the transition.

    @model_validator(mode="before")
    @classmethod
    def _split_csv_lists(cls, data: Any) -> Any:
        return _split_csv(data, ("allowed_roles", "prompt_fields"))


def _split_csv(data: Any, keys: tuple[str, ...]) -> Any:
    """List fields of workflow rows are comma-separated ``LongText`` columns.

    A DB row predating the column (or simply never filled in) stores it as
    SQL ``NULL`` - read back as ``None``, which a bare ``list[str]`` field
    rejects, so that must become ``[]`` too rather than only splitting strings.
    Check columns (and ``message``) read back as ``None`` the same way - dropped so
    the default applies.
    """
    if isinstance(data, dict):
        updates: dict[str, Any] = {}
        for key in keys:
            value = data.get(key)
            if isinstance(value, str):
                updates[key] = [v.strip() for v in value.split(",") if v.strip()]
            elif value is None and key in data:
                updates[key] = []
        data = {**data, **updates}
        # Columns added later (deny_self_approval, confirm, message) are NULL on old rows.
        for key in (
            "require_comment",
            "on_edit",
            "is_initial",
            "is_final",
            "deny_self_approval",
            "confirm",
            "message",
            "approvals_needed",
            "is_rejection",
        ):
            if key in data and data[key] is None:
                del data[key]
    return data


# Permission sub-model


# View configuration sub-models

# Quick filters are not configured here: the list/tree toolbar filter set is
# derived entirely from fields flagged ``in_quick_filter`` in the designer
# (see ``buildQuickFiltersFromFields`` on the frontend).


class CalendarSource(BaseModel):
    """One extra document source overlaid on the calendar view - a row of the
    ``calendar_sources`` child table."""

    ref_doctype: str
    date_field: str
    end_date_field: str | None = None
    label_field: str | None = None
    color: str | None = None
    filters: dict[str, Any] | None = None
    recurring: bool = False
    event_type: Literal["default", "birthday"] = "default"
    show_age: bool = False


class DocTypeCalendarView(BaseModel):
    """Resolved calendar-view config. Assembled by ``DocType.calendar_view`` from
    the flat ``calendar_*`` fields + the ``calendar_sources`` table."""

    field: str  # Principal date field
    end_field: str | None = None
    title_field: str = "name"
    sources: list[CalendarSource] = []


class DocTypeTreeView(BaseModel):
    """Resolved tree-view config. Assembled by ``DocType.tree_view`` from the
    flat ``tree_*`` fields - it is not stored directly."""

    parent_field: str  # fieldname of the Link field pointing to the same DocType
    title_field: str = "name"  # field displayed as node label
    as_of_date_field: str | None = (
        None  # Date field for "as-of" filtering; enables the date picker in tree toolbar
    )
    sort_by: str | None = None  # optional default sort field for tree nodes
    sort_order: Literal["asc", "desc"] = "asc"  # optional default sort direction


class DocTypeGanttView(BaseModel):
    """Resolved Gantt-view config. Assembled by ``DocType.gantt_view`` from the
    flat ``gantt_*`` fields - it is not stored directly.

    Needs a start and an end Date/Datetime field. Optional extras: a numeric
    ``progress_field`` (0–100) fills the bar, ``color_field`` + ``color_map``
    tint it by value, and ``dependencies_field`` (comma-separated document names,
    or a Link) draws finish-to-start arrows between bars.
    """

    start_field: str  # Date/Datetime - where the bar starts
    end_field: str  # Date/Datetime - where the bar ends
    title_field: str = "name"  # field shown as the row/bar label
    progress_field: str | None = None  # Float/Percent 0–100 -> bar fill
    color_field: str | None = None  # field whose value drives the bar colour
    color_map: dict[str, str] | None = None  # { value: '#hex' } for color_field
    default_color: str | None = None  # fallback bar colour
    dependencies_field: str | None = None  # comma-separated predecessor doc names / Link
    group_field: str | None = None  # one row per value, its bars in lanes


class DocTypeMapView(BaseModel):
    """Configuration for the map view - requires a Geolocation field."""

    geo_field: str | None = None  # override auto-detected Geolocation field
    label_field: str | None = None  # field shown in marker popup (defaults to title_field)
    color_field: str | None = None  # field whose value drives marker color
    color_map: dict[str, str] | None = None  # { value: '#hex' } mapping for color_field
    default_color: str | None = None  # fallback marker color
    icon_field: str | None = None  # field holding a lucide icon name for the marker


# Status indicators


class StatusIndicator(BaseModel):
    """Maps a field value to a color and optional icon for status display."""

    value: str  # field value to match
    color: str = "secondary"  # default|secondary|success|info|warn|danger|contrast
    icon: str | None = None  # Lucide icon name, e.g. "circle-check"
    label: str | None = None  # override display label (defaults to value)


# Document actions


class DocTypeAction(BaseModel):
    """Binds one code-registered document action (see ``grunt.actions``) to a
    DocType, with optional presentation overrides.

    ``action`` is the registry key; everything else overrides the registered
    defaults for this DocType only. ``condition`` is a JS expression evaluated
    against ``doc`` on the client - falsy hides the button.
    """

    action: str = ""  # registered action key (blank row is pruned by DocType)
    label: str = ""  # override registered label
    group: str = ""  # toolbar dropdown group (empty -> standalone button)
    variant: str = ""  # button variant override (outline|default|secondary|destructive|success)
    condition: str | None = None  # JS expression on `doc`; falsy -> hidden
    hidden: bool = False  # hard off-switch, keeps the row for later

    @model_validator(mode="before")
    @classmethod
    def _blank_none_strings(cls, data: Any) -> Any:
        """The child-table editor sends ``null`` for empty cells - coerce to ``""``."""
        if isinstance(data, dict):
            data = {
                k: ("" if v is None and k in {"action", "label", "group", "variant"} else v)
                for k, v in data.items()
            }
        return data


# Document links (Connections tab)


class DocTypeLink(BaseModel):
    """Declares one related DocType surfaced on the document "Зв'язки" panel.

    * direct: ``link_doctype`` has a Link field ``link_fieldname`` back to this
      document;
    * via child table: ``parent_doctype`` (a child DocType) carries the Link
      field ``link_fieldname``; ``link_doctype`` is the owning parent type and
      ``table_fieldname`` optionally pins which Table field holds those rows.
    """

    link_doctype: str = ""  # related DocType to list/count (blank row is pruned by DocType)
    link_fieldname: str = ""  # Link field on link_doctype (or parent_doctype) -> this doc
    parent_doctype: str | None = None  # child DocType, when the link lives on a child row
    table_fieldname: str | None = None  # Table field on link_doctype holding those child rows
    group: str = ""  # section grouping on the panel
    label: str = ""  # override display label (default: link_doctype label)
    hidden: bool = False

    @model_validator(mode="before")
    @classmethod
    def _blank_none_strings(cls, data: Any) -> Any:
        """The child-table editor sends ``null`` for empty cells - coerce to ``""``."""
        if isinstance(data, dict):
            str_keys = {"link_doctype", "link_fieldname", "group", "label"}
            data = {k: ("" if v is None and k in str_keys else v) for k, v in data.items()}
        return data


# DocType - main model


class DocType(BaseModel):
    """Top-level metadata definition for a document type."""

    name: str  # PascalCase, globally unique
    label: str  # "Договір постачання"
    module: str  # "crm"
    app: str | None = None  # installed app name (e.g. "hrm"); UI convenience, derived from module
    description: str | None = None  # short human description - tooltips, Studio, docs
    icon: str | None = None  # Lucide icon name (kebab-case) - menu & Workspace

    # Where the documents live: "sql" - the DocType's table in the site's database;
    # "virtual" - no table, the store the controller names (``store_class``).
    storage: Literal["sql", "virtual"] = "sql"

    # Flags
    is_child: bool = False  # True -> used inside a TABLE field
    # Child DocTypes: how a Table field of it shows its rows - a search box once
    # there are more rows than ``rows_threshold_for_grid_search`` (default 20),
    # pages of ``grid_page_length`` rows (default 50). 0 turns either off.
    grid_page_length: Annotated[int, Field(ge=0)] | None = None
    rows_threshold_for_grid_search: Annotated[int, Field(ge=0)] | None = None
    is_singleton: bool = False  # only one document per DocType
    is_tree: bool = False  # True -> hierarchical; requires tree_view.parent_field
    is_log: bool = False  # True -> operational log, excluded from global search index
    # False -> documents stay out of the global search index (plumbing,
    # telemetry, big reference directories); list & Link search are unaffected.
    in_global_search: bool = True
    # Documents older than this (by retention_date_field, default created_at)
    # are deleted by the nightly retention job (grunt.tasks.retention).
    # is_log DocTypes fall back to SystemSettings.log_retention_days -> 30.
    retention_days: int | None = None
    retention_date_field: str | None = None
    # to name the self-referential Link
    track_changes: bool = True  # audit log
    # Versions kept per document (oldest dropped past it); 0 - all of them.
    max_versions: Annotated[int, Field(ge=0)] = 50
    track_seen: bool = False  # record which users have opened each document (_seen column)
    track_views: bool = False  # log every document open to ViewLog (throttled 1/user/doc/hour)
    track_deletions: bool = True  # False -> skip the restorable DeletedDocument snapshot on delete
    track_activity: bool = True  # False: no ActivityLog rows (high-churn system doctypes)
    # True -> excluded from the GLOBAL feed only, still shown in this doctype's own
    # document timelines (for admin/config records: roles, print formats, etc.)
    hide_from_activity_feed: bool = False
    # True -> files uploaded to these documents default to is_public (public
    # website content); otherwise an attachment is private to its document.
    public_attachments: bool = False
    # True -> a file attached to these documents is always private: an upload
    # asking for is_public is stored private, and it can't be made public later
    # (sensitive records: personnel files, citizens' appeals). Excludes public_attachments.
    force_private_attachments: bool = False
    # True -> documents can carry qualified electronic signatures (КЕП). The
    # framework only declares it; an e-signature app (esign) adds the «Sign»
    # action, stores the signatures and guards signed documents.
    is_signable: bool = False
    # True -> a record marked is_standard ships with its app as JSON files
    # (grunt.standard_records): written on save in developer mode, applied by
    # `grunt migrate`. Adds the is_standard / app fields when missing.
    standard_records: bool = False
    # Sources of read access: [<doctype field>, <id field>] pairs and/or Link
    # fieldnames - a row pointing at a document is readable exactly when that
    # document is (comments, tags, attachments, files in a folder, shares).
    # [<Table field>, <doctype field>, <id field>] - the references are rows of
    # a child table, one document per row (contacts, addresses: ``links``).
    # Child rows always follow their parent. See grunt.permissions.query.
    access_from: list[str | list[str]] | None = None
    # True -> write and delete follow the sources too: a user who may write one
    # of the documents a row points at may change it, and only such documents
    # can be added to (or dropped from) its references.
    access_from_write: bool = False
    # Roles whose own rules decide every row of a DocType with ``access_from``
    # (System Manager over all change suggestions). With it set, every other
    # role reads a row only through what it points at: rows pointing at nothing,
    # or at a removed DocType, are those roles' alone.
    access_from_roles: list[str] | None = None
    # True -> a row naming a DocType in a [<doctype field>, <id field>] source
    # but no document (a suggestion to create one, a note on the DocType as a
    # whole) follows that DocType, DocType level. Off, such a row points at
    # nothing (a file uploaded from a new form stays its owner's).
    access_from_doctype: bool = False
    # A column listing, comma-separated, fields of the document a row is about
    # (a change suggestion's ``fields``): a row naming a field hidden from the
    # user on that DocType is not readable through it.
    access_from_fields: str | None = None
    # Fields an ``after_read`` hook masks row by row (a change suggestion's
    # values and note, by the target's hidden fields - System Manager's too): no
    # role may filter, sort, group, aggregate or search by them - each would
    # tell a masked value by which rows match.
    masked_fields: list[str] | None = None
    quick_entry: bool = False  # True -> "Create" opens a dialog instead of full form
    # False -> the form has no "Duplicate" (a document that must not be copied).
    allow_duplicate: bool = True
    # Hovering a link to a document of this DocType pops up a card with its
    # title, image and the in_preview fields (required fields when none set).
    show_preview_popup: bool = False
    # Incoming mail (grunt.email.routing): a mailbox whose ``append_to`` names
    # this DocType turns a new letter into a document, the sender's address
    # into ``sender_field`` and the subject into ``subject_field``; replies in
    # the same thread land on that document.
    email_append_to: bool = False
    sender_field: str | None = None
    subject_field: str | None = None

    # Web view - each document is also a public page (see grunt.website.generator).
    # URL: <app mount>/<web_route>/<doc route> - the app mount follows the www/
    # rule ("" for core/primary web app, "/<app>" otherwise); <doc route> is the
    # document's `route` field when it has one (auto-filled from the title),
    # else its name. Only guest-visible pages are served - the site has no
    # login cookie, so a signed-in reader can't be told apart from a guest.
    has_web_view: bool = False
    allow_guest_to_view: bool = False
    index_web_pages_for_search: bool = True  # False -> noindex + left out of sitemap.xml
    web_route: str | None = None  # URL prefix, e.g. "news"
    is_published_field: str | None = None  # Check field gating the page; None -> every doc

    # Lifecycle markers (UI-only; no behavioural effect)
    beta: bool = False  # show a "Beta" badge - feature still under development
    deprecated: bool = False  # show a warning banner - kept for compatibility, avoid new use

    # Fields
    fields: list[DocField] = []

    # View configuration
    default_view: str | None = None  # "list" | "kanban" | "calendar" | "gantt" | "tree" | "map"
    sort_field: str | None = None  # list order when the request sends none (else modified_at)
    sort_order: Literal["asc", "desc"] = "desc"
    # The list's default columns, in order - set by "Save as default for all"
    # (grunt.api.v1.view_settings.save_list_defaults); none - the in_list_view fields.
    list_columns: list[str] | None = None
    form_show_sidebar: bool = True  # False -> hide the document detail sidebar on the form
    kanban_column_field: str | None = None  # Select field grouping the kanban columns
    map_view: DocTypeMapView | None = None

    # Calendar view - principal date field + optional extra document sources.
    # The assembled config is exposed via `.calendar_view`.
    calendar_date_field: str | None = None
    calendar_end_date_field: str | None = None
    calendar_title_field: str | None = None  # None -> falls back to title_field
    calendar_sources: list[CalendarSource] = []

    # Gantt view - time-scaled bars. Needs start + end Date/Datetime fields;
    # the assembled config is exposed via `.gantt_view`.
    gantt_start_field: str | None = None
    gantt_end_field: str | None = None
    gantt_title_field: str | None = None  # None -> falls back to title_field
    gantt_progress_field: str | None = None  # Float/Int/Percent 0–100 -> bar fill
    gantt_color_field: str | None = None
    gantt_color_map: dict[str, str] | None = None  # { value: '#hex' }
    gantt_default_color: str | None = None
    gantt_dependencies_field: str | None = None
    # One row per value (e.g. the employee of a leave), its bars stacked in lanes
    gantt_group_field: str | None = None

    # Tree view - hierarchy via a self-referential Link (`tree_parent_field`).
    # Gated by `is_tree`; the assembled config is exposed via `.tree_view`.
    tree_parent_field: str | None = None
    tree_title_field: str | None = None  # node label; None -> falls back to title_field
    tree_as_of_date_field: str | None = None  # Date field enabling the "as-of" picker
    tree_sort_by: str | None = None
    tree_sort_order: Literal["asc", "desc"] = "asc"
    # True -> sharing a node (SharedWith) also shares its whole subtree
    shares_cover_subtree: bool = False

    # Status display - field whose value is the document status, plus the
    # value -> colour/icon/label indicators used by list/form/kanban badges.
    status_field: str | None = None
    status_indicators: list[StatusIndicator] = []

    # Custom document actions - code-registered, bound here (see grunt.actions)
    actions: list[DocTypeAction] = []

    # Related document types shown on the "Зв'язки" panel (see grunt.document.connections)
    links: list[DocTypeLink] = []

    # Business logic
    permissions: list[DocPermission] = []
    # Core DocTypes: `permissions` as last taken from the bundled JSON (None -
    # unknown). Stored permissions still equal to it were never customised, so
    # a JSON change may replace them; see DocTypeRegistry._inject_core().
    # Database-only - never exported to the JSON file.
    permissions_base: list[DocPermission] | None = None
    # The JSON's rules changed while the site kept its own - for the admin to
    # review (grunt.metadata.permission_layers). Database-only too.
    permissions_outdated: bool = False

    # Naming / display
    autoname: str | None = None  # "CONTR-.YYYY.-.####" or "field:title"
    # Date/Datetime field whose value gives the YYYY/MM/DD of the name (default: today)
    naming_date_field: str | None = None
    # Official number, given on registration and without gaps (grunt.naming.numbers):
    # the read-only Data field holding it and its pattern (".###./{dept}"; empty -
    # the controller's number_pattern()), how often the count starts again from 1,
    # the status_field value that gives the number (empty - on creation) and the
    # Date field it is counted by (empty - today).
    number_field: str | None = None
    number_pattern: str | None = None
    number_period: Literal["Yearly", "Monthly", "Never"] = "Yearly"
    number_on_state: str | None = None
    number_date_field: str | None = None
    title_field: str = "name"  # field used as document title
    image_field: str | None = None  # field (Image/Attach) used as document avatar

    # Search
    search_fields: list[str] = []

    # Composite (multi-column) indexes - single-column indexes use field.index
    # instead. Each entry is an ordered list of fieldnames, e.g.
    # [["reference_doctype", "reference_id"]].
    indexes: list[list[str]] = []
    # Composite unique constraints - single-field ones use field.unique instead.
    # Each entry is a list of two or more fieldnames whose values together may
    # not repeat, e.g. [["employee", "year"]]. A row with any of them empty is
    # left out (as for field.unique) - on MySQL only NULL is: its index is not
    # partial, so '' is a value there. Created as a unique index by the schema
    # sync, which refuses it while existing rows repeat the values.
    unique_together: list[list[str]] = []

    # Override physical table name - used to pin core/system DocTypes to their
    # legacy ORM table names (e.g. "grunt_server_script" instead of "grunt_core_server_script").
    table_name: str | None = None

    model_config = {"use_enum_values": True}

    @field_validator("number_period", mode="before")
    @classmethod
    def _default_number_period(cls, value: Any) -> Any:
        return value or "Yearly"  # the form sends an emptied Select as ""

    @property
    def has_table(self) -> bool:
        """Whether the documents are rows of the DocType's own table (``storage``
        is ``"sql"``) - so it has a schema to sync, rows to count or purge."""
        return self.storage == "sql"

    @property
    def calendar_view(self) -> DocTypeCalendarView | None:
        """Assembled calendar-view config from the flat ``calendar_*`` fields +
        ``calendar_sources``, or None when no principal date field is set.
        Read-only - not serialised."""
        if not self.calendar_date_field:
            return None
        return DocTypeCalendarView(
            field=self.calendar_date_field,
            end_field=self.calendar_end_date_field,
            title_field=self.calendar_title_field or self.title_field or "name",
            sources=self.calendar_sources,
        )

    @property
    def gantt_view(self) -> DocTypeGanttView | None:
        """Assembled Gantt-view config from the flat ``gantt_*`` fields, or None
        when no start/end field is set. Read-only - not serialised."""
        if not self.gantt_start_field or not self.gantt_end_field:
            return None
        return DocTypeGanttView(
            start_field=self.gantt_start_field,
            end_field=self.gantt_end_field,
            title_field=self.gantt_title_field or self.title_field or "name",
            progress_field=self.gantt_progress_field,
            color_field=self.gantt_color_field,
            color_map=self.gantt_color_map,
            default_color=self.gantt_default_color,
            dependencies_field=self.gantt_dependencies_field,
            group_field=self.gantt_group_field,
        )

    @property
    def tree_view(self) -> DocTypeTreeView | None:
        """Assembled tree-view config from the flat ``tree_*`` fields, or None
        when this DocType isn't a configured tree. Read-only - not serialised."""
        if not self.is_tree or not self.tree_parent_field:
            return None
        return DocTypeTreeView(
            parent_field=self.tree_parent_field,
            title_field=self.tree_title_field or self.title_field or "name",
            as_of_date_field=self.tree_as_of_date_field,
            sort_by=self.tree_sort_by,
            sort_order=self.tree_sort_order,
        )

    @model_validator(mode="before")
    @classmethod
    def _renamed_access_from(cls, data: Any) -> Any:
        """``inherit_permission_from`` became ``access_from`` - read the old key
        as the new one (same meaning: nothing is widened or narrowed), so a
        definition stored before migration 0027 or an app not updated yet keeps
        loading. ``access_from`` wins when both are present."""
        if isinstance(data, dict) and "inherit_permission_from" in data:
            data = dict(data)
            old = data.pop("inherit_permission_from")
            if old and not data.get("access_from"):
                data["access_from"] = old
        return data

    @model_validator(mode="after")
    def _prune_incomplete_child_rows(self) -> DocType:
        """Drop half-filled ``actions`` / ``links`` rows left behind in the editor."""
        self.actions = [a for a in self.actions if a.action.strip()]
        self.links = [link for link in self.links if link.link_doctype.strip()]
        return self

    @model_validator(mode="after")
    def _forbid_doctype_field(self) -> DocType:
        """A document's JSON names its DocType under ``"doctype"`` - no field may take it."""
        if any(f.fieldname == "doctype" for f in self.fields):
            raise ValueError(
                f"DocType '{self.name}': 'doctype' is reserved, name the field 'ref_doctype'"
            )
        return self

    @model_validator(mode="after")
    def _attachments_public_or_private(self) -> DocType:
        """``public_attachments`` and ``force_private_attachments`` contradict each other."""
        if self.public_attachments and self.force_private_attachments:
            raise ValueError(
                f"DocType '{self.name}': attachments can't be both public and always private"
            )
        return self

    @model_validator(mode="after")
    def _add_standard_record_fields(self) -> DocType:
        if not self.standard_records:
            return self
        names = {f.fieldname for f in self.fields}
        if "is_standard" not in names:
            self.fields.append(
                DocField(
                    fieldname="is_standard",
                    label="Standard",
                    fieldtype="Check",
                    in_list_view=True,
                    in_filter=True,
                    description="Ships with the app as JSON files - edits are saved to the app",
                )
            )
        if "app" not in names:
            self.fields.append(
                DocField(
                    fieldname="app",
                    label="App",
                    fieldtype="Link",
                    options="GruntInstalledApp",
                    depends_on="is_standard",
                    mandatory_depends_on="is_standard",
                )
            )
        return self

    @model_validator(mode="after")
    def _drop_child_permissions(self) -> DocType:
        """Child rows take their access from the parent document (grunt.permissions.query)."""
        if self.is_child:
            self.permissions = []
        return self
