/**
 * List filters as the filter bar holds them: conditions and one level of
 * AND/OR groups (`ListFilter[]`, the array itself is ANDed).
 *
 * The backend form is `filtersToRaw` (core/filterOps.ts); `rawToFilters` reads
 * it back from a URL.
 */
import type { ActiveFilter, DocField, FilterGroup, ListFilter } from '@/types'
import {
  MULTI_VALUE_OPS, NO_VALUE_OPS, displayOp, isGroup, opLabel, splitFilterKey, type RawFilters,
} from '@/core/filterOps'
import { formatValue } from '@/core/formatValue'
import { parseRelativeDays } from '@/core/relativeDate'
import { fieldSelectOptions } from '@/lib/selectOptions'

type Translate = (key: string) => string

/** Every condition, those inside groups included. */
export function conditionsOf(filters: ListFilter[]): ActiveFilter[] {
  return filters.flatMap((f) => (isGroup(f) ? conditionsOf(f.items) : [f]))
}

/** The items of a group (or the list itself, `all`) without needless groups: an
 * empty one goes, one with a single item is that item, one that joins the same
 * way as its parent is part of it. */
function simplify(items: ListFilter[], match: FilterGroup['match']): ListFilter[] {
  return items.flatMap((item) => {
    if (!isGroup(item)) return [item]
    const inner = simplify(item.items, item.match)
    return inner.length < 2 || item.match === match ? inner : [{ match: item.match, items: inner }]
  })
}

export function normalizeFilters(filters: ListFilter[]): ListFilter[] {
  const items = simplify(filters, 'all')
  // A group unwrapped to one item may itself be a group of the parent's kind.
  return items.some((i) => isGroup(i) && i.match === 'all') ? simplify(items, 'all') : items
}

/** The dicts of a `$and` / `$or` value (a list, or its JSON); null - broken. */
function groupItems(value: unknown): RawFilters[] | null {
  let list = value
  if (typeof value === 'string') {
    try {
      list = JSON.parse(value)
    } catch {
      return null
    }
  }
  const valid = Array.isArray(list) && list.length > 0
    && list.every((i) => i && typeof i === 'object' && !Array.isArray(i) && Object.keys(i).length > 0)
  return valid ? (list as RawFilters[]) : null
}

function readRaw(raw: Record<string, unknown>, fields: DocField[]): ListFilter[] | null {
  const out: ListFilter[] = []
  for (const [key, value] of Object.entries(raw)) {
    if (key === '$and' || key === '$or') {
      const items = groupItems(value)?.map((item) => readRaw(item, fields))
      if (!items || items.some((i) => i === null)) return null
      out.push({
        match: key === '$or' ? 'any' : 'all',
        items: items.map((i): ListFilter => ({ match: 'all', items: i! })),
      })
      continue
    }
    const [fieldname, backendOp] = splitFilterKey(key)
    const field = fields.find((f) => f.fieldname === fieldname)
    const text = Array.isArray(value) ? value.join(',') : String(value)
    out.push({
      fieldname, op: displayOp(backendOp, text), value: text,
      label: field?.label || fieldname, fieldtype: field?.fieldtype,
    })
  }
  return out
}

/** Backend filters as the filter bar shows them. A broken group (a hand-edited
 * URL) is skipped whole. */
export function rawToFilters(raw: Record<string, unknown>, fields: DocField[]): ListFilter[] {
  return normalizeFilters(Object.entries(raw).flatMap(([key, value]) => readRaw({ [key]: value }, fields) ?? []))
}

function valueText(f: ActiveFilter, t: Translate, field?: DocField): string {
  if (f.displayValue) return f.displayValue
  const captions = field ? new Map(fieldSelectOptions(field).map((o) => [o.value, o.label])) : null
  const one = (value: string) => {
    if (value === '@me') return t('Me')
    const days = parseRelativeDays(value)
    if (days !== null) return days ? `${t('today')} ${days > 0 ? '+' : ''}${days}` : t('today')
    if (f.fieldtype === 'Check') return t(value === '1' || value === 'true' ? 'Yes' : 'No')
    if (f.fieldtype === 'Date' || f.fieldtype === 'Datetime') return formatValue({ fieldtype: f.fieldtype }, value)
    return captions?.get(value) ?? value
  }
  return MULTI_VALUE_OPS.includes(f.op) ? f.value.split(',').map(one).join(', ') : one(f.value)
}

/** A filter as text for a chip: `Status = Open or Qty > 5`. */
export function filterText(f: ListFilter, t: Translate, fields: DocField[] = []): string {
  if (isGroup(f)) {
    return f.items
      .map((i) => (isGroup(i) ? `(${filterText(i, t, fields)})` : filterText(i, t, fields)))
      .join(` ${t(f.match === 'any' ? 'or' : 'and')} `)
  }
  const label = opLabel(f.op, t, true)
  const op = label.charAt(0).toLocaleLowerCase() + label.slice(1)
  const field = fields.find((x) => x.fieldname === f.fieldname)
  const name = field?.label ?? f.label // one read from a URL may hold only the fieldname
  if (f.op in NO_VALUE_OPS) return `${name} ${op}`
  return `${name} ${op} ${valueText(f, t, field)}`
}
