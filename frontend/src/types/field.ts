/** Field metadata and the runtime field-component contract. */

/**
 * Field type identifier. Fully open - the real set is resolved at runtime by
 * the field registry (src/core/fieldRegistry.ts), which discovers core types
 * from the manifest.json files under components/fields/ and lets any plugin
 * app add its own via registerField().
 */
export type FieldType = string

/** Standard props contract for runtime field components */
export interface BaseFieldProps {
  field: DocField
  modelValue: unknown
  disabled?: boolean
  error?: string
  doc?: Record<string, unknown>
}

export interface IndexHint {
  field: string
  reason: string
}

export interface DocField {
  fieldname: string
  label: string
  fieldtype: FieldType
  // Validation
  required?: boolean
  unique?: boolean
  index?: boolean
  /** Changes leave no version or activity entry (system-maintained values). */
  no_history?: boolean
  /** Decimal places (Float / Currency / Percent); Currency defaults to 2. */
  precision?: number
  /** Not carried over by "Duplicate" / grunt.copy_doc. */
  no_copy?: boolean
  secret?: boolean
  /** Left out of the standard print. */
  print_hide?: boolean
  /** Not printed when zero / unchecked (an empty value never is). */
  print_hide_if_no_value?: boolean
  /** Attach / Image / RichText: upload without choosing a folder (My files / Attachments / …). */
  quick_upload?: boolean
  /** Attach / Image: uploads are public even when the DocType keeps attachments private. */
  make_attachment_public?: boolean
  /** Column width in a printed child table (CSS: `30%`, `40mm`). */
  print_width?: string | null
  /** Read-only once saved with a value (the server refuses a change too). */
  set_only_once?: boolean
  read_only?: boolean
  hidden?: boolean
  bold?: boolean
  // Display
  /** Draws the field instead of the type's component - see core/fieldAppearances.ts. */
  appearance?: string | null
  in_list_view?: boolean
  in_filter?: boolean
  in_quick_filter?: boolean
  /** Date/Datetime quick filter: 'year' - pick a calendar year (`field__year`) instead of a date. */
  quick_filter_mode?: 'year' | null
  /** Editable inline in the Report (spreadsheet) grid view. */
  editable_in_grid?: boolean
  /** Not offered when picking report / list columns. */
  report_hide?: boolean
  /** Help link shown next to the label. */
  documentation_url?: string | null
  // Type-specific
  options?: string
  /** Select / MultiSelect - captions go through the translation catalog. */
  translatable?: boolean
  /** Served for `translatable` fields: {stored value: caption in the user's language}. */
  option_labels?: Record<string, string>
  /** Select / MultiSelect: options in alphabetical order of their captions. */
  sort_options?: boolean
  // Name of a backend registry source whose values replace `options` - see
  // grunt.metadata.dynamic_options. Already resolved into `options` by the
  // time the schema reaches the frontend; kept here for completeness.
  options_source?: string | null
  // Name of a backend schema registry source (grunt.metadata.dynamic_options)
  // whose {key: fields} variants are resolved into `dynamic_schemas` at
  // schema-serve time. `dynamic_schema_key` names the sibling field in the
  // same row whose value selects which variant applies.
  dynamic_schema_source?: string | null
  dynamic_schema_key?: string | null
  dynamic_schemas?: Record<string, DocField[]>
  default?: unknown
  description?: string
  placeholder?: string
  // Validation rules
  min_value?: number
  max_value?: number
  max_length?: number
  min_length?: number
  regex?: string
  /** Date / Datetime: an ISO date or `today` / `today±N`. */
  min_date?: string
  max_date?: string
  /** Shown instead of the default message when a rule is broken. */
  validation_message?: string
  // Conditional
  depends_on?: string
  mandatory_depends_on?: string
  /** Required once the document is in a final workflow state (`workflow_final_states`). */
  required_on_final?: boolean
  /** Read-only when this condition holds (evalCondition, the form only). */
  read_only_depends_on?: string
  formula?: string | null
  // Aggregation
  aggregate_function?: string | null
  aggregate_table?: string | null
  aggregate_field?: string | null
  // Link
  link_filters?: string | null
  /** Link / MultiLink: what happens here when the linked document is deleted; empty - the link stays. */
  on_delete?: 'restrict' | 'clear' | 'cascade' | 'ask' | null
  // Quick Entry
  in_quick_entry?: boolean
  /** Shown in the link hover card (DocType.show_preview_popup). */
  in_preview?: boolean
  // Layout
  columns?: number
  collapsible?: boolean
  /** Tab fields only - render the "Зв'язки" (connections) panel inside this tab. */
  show_connections?: boolean
  icon?: string
  /** Tab fields only - mount a bespoke component as the tab body (e.g. "DesignerTab"). */
  tab_component?: string
  /** App whose `doctype_ext/` added this field to another app's DocType. */
  source_app?: string | null
  /** Values of this field that other apps' properties replaced: app -> {attribute: own value}. */
  ext_base?: Record<string, Record<string, unknown>> | null
  insert_after?: string | null
  // Virtual
  is_virtual?: boolean
  read_formula?: string | null
  // Fetch From
  fetch_from?: string | null
  // fetch_from fills the field only while it is empty
  fetch_if_empty?: boolean
  // A new document starts with the value this user chose last time here
  remember_last_selected_value?: boolean
  // Named validator (e.g. "email", "phone", "url", "iban_ua")
  validator?: string | null
  // Password field - show a live checklist of the SystemSettings password policy.
  show_strength?: boolean
  // Table field - group rows by this child fieldname
  group_by?: string | null
}
