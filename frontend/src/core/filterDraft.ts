/**
 * The filter editor's working copy: rows being typed (a value may be empty)
 * and one level of groups. Applied through `fromDraft`.
 */
import type { ActiveFilter, DocField, FilterGroup, ListFilter } from '@/types'
import { normalizeFilters } from '@/core/filterGroups'
import { MULTI_VALUE_OPS, NO_VALUE_OPS, isGroup } from '@/core/filterOps'
import { getFilterConfig } from '@/core/filterRegistry'

export interface DraftRow {
  fieldname: string
  op: string
  value: string
  displayValue: string
}

export interface DraftGroup {
  match: FilterGroup['match']
  rows: DraftRow[]
  /** Groups inside this one (from a link or a script) - kept, not editable. */
  nested: FilterGroup[]
}

export interface FilterDraft {
  match: FilterGroup['match']
  items: (DraftRow | DraftGroup)[]
}

export const isDraftGroup = (i: DraftRow | DraftGroup): i is DraftGroup => 'rows' in i

export function toRow(f: ActiveFilter): DraftRow {
  return { fieldname: f.fieldname, op: f.op, value: f.value, displayValue: f.displayValue ?? '' }
}

export function withOp(row: DraftRow, op: string): DraftRow {
  const next = { ...row, op }
  // Leaving a list operator: keep just the first value.
  if (MULTI_VALUE_OPS.includes(row.op) && !MULTI_VALUE_OPS.includes(op)) {
    next.value = row.value.split(',')[0] ?? ''
    next.displayValue = ''
  }
  if (op in NO_VALUE_OPS) return { ...next, value: NO_VALUE_OPS[op], displayValue: '' }
  if (row.op in NO_VALUE_OPS) next.value = ''
  return next
}

/** A row for *field* with its first operator and no value. */
export function newRow(field?: DocField): DraftRow {
  const row = { fieldname: field?.fieldname ?? '', op: '=', value: '', displayValue: '' }
  return withOp(row, field ? getFilterConfig(field.fieldtype).operators[0] : '=')
}

/** The condition of a row; null while it has no field or value. */
export function toCondition(row: DraftRow, fields: DocField[]): ActiveFilter | null {
  const field = fields.find((f) => f.fieldname === row.fieldname)
  if (!row.fieldname || !row.value) return null
  return {
    fieldname: row.fieldname,
    label: field?.label ?? row.fieldname,
    fieldtype: field?.fieldtype,
    op: row.op,
    value: row.value,
    displayValue: row.displayValue || undefined,
  }
}

export function toDraft(filters: ListFilter[]): FilterDraft {
  // One OR group is the whole filter with "any" chosen at the top.
  const [only] = filters
  const top: FilterGroup = filters.length === 1 && isGroup(only) ? only : { match: 'all', items: filters }
  return {
    match: top.match,
    items: top.items.map((i) => isGroup(i)
      ? {
          match: i.match,
          rows: i.items.flatMap((x) => (isGroup(x) ? [] : [toRow(x)])),
          nested: i.items.filter(isGroup),
        }
      : toRow(i)),
  }
}

export function fromDraft(draft: FilterDraft, fields: DocField[]): ListFilter[] {
  const condition = (row: DraftRow): ListFilter[] => {
    const c = toCondition(row, fields)
    return c ? [c] : []
  }
  return normalizeFilters([{
    match: draft.match,
    items: draft.items.flatMap((i): ListFilter[] => isDraftGroup(i)
      ? [{ match: i.match, items: [...i.rows.flatMap(condition), ...i.nested] }]
      : condition(i)),
  }])
}
