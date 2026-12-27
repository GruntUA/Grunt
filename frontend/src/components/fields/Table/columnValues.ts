/**
 * What the grid's columns can show, and how their values are ordered and listed
 * in a column's menu.
 */
import type { DocField } from '@/types'
import { getFieldDef, getStorageClass, hasTrait, isDateType, isNumericType } from '@/core/fieldRegistry'
import { INLINE_TYPES } from './useTableCell'

type Data = Record<string, unknown>

/** Whether a grid cell can show the field: a plain value, not a document, markup or a secret. */
export function fitsGrid(f: DocField): boolean {
  if (INLINE_TYPES.has(f.fieldtype) || f.fieldtype === 'MultiSelect') return true
  const def = getFieldDef(f.fieldtype)
  if (!def || def.non_groupable || hasTrait(f.fieldtype, 'sensitive')) return false
  return !['none', 'json'].includes(getStorageClass(f.fieldtype))
}

const isEmpty = (v: unknown) => v === null || v === undefined || v === ''

/** Order of two rows by a column, or null when one of the cells is empty (it goes last). */
export function compareCells(
  f: DocField | undefined,
  a: Data,
  b: Data,
  text: (row: Data, fieldname: string) => string,
): number | null {
  if (!f) return 0
  const [x, y] = [a[f.fieldname], b[f.fieldname]]
  if (getStorageClass(f.fieldtype) === 'bool') return Number(!!x) - Number(!!y)
  if (isEmpty(x) || isEmpty(y)) return isEmpty(x) && isEmpty(y) ? 0 : null
  if (isNumericType(f.fieldtype)) return Number(x) - Number(y)
  // ISO text sorts as time does; its display text doesn't.
  if (isDateType(f.fieldtype) || getStorageClass(f.fieldtype) === 'time') {
    return String(x) < String(y) ? -1 : Number(String(x) > String(y))
  }
  return text(a, f.fieldname).localeCompare(text(b, f.fieldname), undefined, { numeric: true })
}

/** The different texts of a column with their row counts, in the column's order; '' - empty cells. */
export function columnValues(
  f: DocField,
  rows: Data[],
  text: (row: Data, fieldname: string) => string,
): { text: string; count: number }[] {
  const found = new Map<string, { row: Data; count: number }>()
  for (const row of rows) {
    const key = text(row, f.fieldname)
    const known = found.get(key)
    if (known) known.count++
    else found.set(key, { row, count: 1 })
  }
  return [...found]
    .sort(([x, a], [y, b]) => Number(!x) - Number(!y) || (compareCells(f, a.row, b.row, text) ?? 0))
    .map(([key, { count }]) => ({ text: key, count }))
}
