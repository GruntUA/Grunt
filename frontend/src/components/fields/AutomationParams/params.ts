// An automation step's parameters: which ones the editor shows and how the
// {field: value} pairs of "Change fields" / "Create a document" are edited.

export interface ParamSpec {
  fieldname: string
  label?: string
  fieldtype: string
  options?: string | null
  description?: string
  required?: boolean
  default?: unknown
  control?: 'field' | 'field_values' | 'doc_action' | 'action_args'
  fieldtypes?: string[]
  doctype_param?: string
  templatable?: boolean
  link_filters?: Record<string, unknown>
  depends_on?: Record<string, unknown>
}

export interface StepSpec {
  key: string
  label: string
  description: string
  needs_doc: boolean
  params: ParamSpec[]
}

export interface ActionSpec {
  key: string
  label: string
  fields: ParamSpec[]
}

export interface FieldChoice {
  fieldname: string
  label?: string
  fieldtype: string
  options?: string | null
}

export type Params = Record<string, unknown>

// Values, not layout or tables.
const SKIP = new Set([
  'Section', 'Column', 'Tab', 'HTML', 'HTMLView', 'Button', 'Table', 'MultiLink', 'Image', 'Signature',
])

export function parseParams(value: unknown): Params {
  if (!value) return {}
  if (typeof value === 'string') {
    try {
      const parsed = JSON.parse(value)
      return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
    } catch {
      return {}
    }
  }
  return typeof value === 'object' && !Array.isArray(value) ? { ...(value as Params) } : {}
}

/** A param shows when each `depends_on` param holds the value it names. */
export function isVisible(spec: ParamSpec, params: Params): boolean {
  return Object.entries(spec.depends_on ?? {}).every(([name, value]) => params[name] === value)
}

/** The document's fields a param may name (`fieldtypes` narrows them). */
export function fieldChoices(fields: FieldChoice[] | undefined, fieldtypes?: string[]): FieldChoice[] {
  return (fields ?? []).filter(
    (f) => f.fieldname && !SKIP.has(f.fieldtype) && (!fieldtypes?.length || fieldtypes.includes(f.fieldtype)),
  )
}

/** *params* with *name* set; an empty value removes it. */
export function withParam(params: Params, name: string, value: unknown): Params {
  const next = { ...params }
  if (value === undefined || value === null || value === '') delete next[name]
  else next[name] = value
  return next
}

export type FieldValues = Record<string, unknown>

export function asFieldValues(value: unknown): FieldValues {
  return parseParams(value)
}

/** Rename the pair's field, keeping its value and its place. */
export function renameField(values: FieldValues, from: string, to: string): FieldValues {
  if (!to || from === to || to in values) return values
  return Object.fromEntries(Object.entries(values).map(([k, v]) => (k === from ? [to, v] : [k, v])))
}

/** The first of *choices* not used yet - for "Add a field". */
export function nextFreeField(values: FieldValues, choices: FieldChoice[]): string | null {
  return choices.find((c) => !(c.fieldname in values))?.fieldname ?? null
}
