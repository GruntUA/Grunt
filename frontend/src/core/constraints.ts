/**
 * Composite constraints of a DocType - `unique_together` and `indexes` - as
 * Studio edits them: which fields may take part, keeping the entries in step
 * when a field is renamed or removed, and the server's DUPLICATE_DATA refusal.
 */
import type { DocType } from '@/types'
import { getNonPhysicalTypeSet } from '@/core/fieldRegistry'

export type ConstraintKind = 'unique_together' | 'indexes'

/** A child table's own columns a constraint may add - "unique per parent". */
export const PARENT_COLUMNS = ['parent_doctype', 'parent_name', 'parent_field'] as const

/** Columns every table has - never a field of a constraint. */
const SYSTEM_COLUMNS = new Set(['id', 'name', 'owner', 'created_at', 'modified_at', 'modified_by', 'idx'])

export interface ConstraintField {
  fieldname: string
  label: string
  /** One of the child table's parent_* columns. */
  parent?: boolean
}

/** The stored fields of *doctype* a constraint may name, in form order - for a
 *  child table also its parent_* columns. */
export function constraintFields(
  doctype: Pick<DocType, 'fields' | 'is_child'> | null,
  nonPhysical: Set<string> = getNonPhysicalTypeSet(),
): ConstraintField[] {
  if (!doctype) return []
  const out: ConstraintField[] = (doctype.fields ?? [])
    .filter((f) => f.fieldname && !nonPhysical.has(f.fieldtype) && !f.is_virtual && !SYSTEM_COLUMNS.has(f.fieldname))
    .map((f) => ({ fieldname: f.fieldname, label: f.label || f.fieldname }))
  if (doctype.is_child) {
    for (const c of PARENT_COLUMNS) out.push({ fieldname: c, label: c, parent: true })
  }
  return out
}

/** Whether *a* and *b* are the same entry - a unique constraint ignores the
 *  order of its fields, an index does not. */
export function sameEntry(kind: ConstraintKind, a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  if (kind === 'indexes') return a.every((f, i) => f === b[i])
  const set = new Set(a)
  return b.every((f) => set.has(f))
}

/** *entries* with field *from* renamed to *to* - `undefined` when none named it. */
export function renameInEntries(entries: string[][] | undefined, from: string, to: string): string[][] | undefined {
  if (!entries?.some((e) => e.includes(from))) return undefined
  return entries.map((e) => e.map((f) => (f === from ? to : f)))
}

/** *entries* without the *removed* fields; an entry left with fewer than two
 *  fields is dropped (it would fail validation), and one left the same as
 *  another. `undefined` when none changed. */
export function dropFromEntries(
  kind: ConstraintKind,
  entries: string[][] | undefined,
  removed: Set<string>,
): string[][] | undefined {
  if (!removed.size || !entries?.some((e) => e.some((f) => removed.has(f)))) return undefined
  const out: string[][] = []
  for (const e of entries.map((e) => e.filter((f) => !removed.has(f)))) {
    // [a, b, c] and [a, b] without c: one entry - two would be one index name twice
    if (e.length >= 2 && !out.some((o) => sameEntry(kind, o, e))) out.push(e)
  }
  return out
}

/** `{unique_together, indexes}` changes for a field renamed from *from* to *to*. */
export function renameConstraints(doctype: DocType, from: string, to: string): Partial<DocType> {
  const patch: Partial<DocType> = {}
  const unique = renameInEntries(doctype.unique_together, from, to)
  const indexes = renameInEntries(doctype.indexes, from, to)
  if (unique) patch.unique_together = unique
  if (indexes) patch.indexes = indexes
  return patch
}

/** `{unique_together, indexes}` changes for fields no longer in *doctype*
 *  (removed with their section or tab, or one by one). */
export function pruneConstraints(doctype: DocType, before: Set<string>): Partial<DocType> {
  const now = new Set(doctype.fields.map((f) => f.fieldname))
  const removed = new Set([...before].filter((f) => !now.has(f)))
  const patch: Partial<DocType> = {}
  const unique = dropFromEntries('unique_together', doctype.unique_together, removed)
  const indexes = dropFromEntries('indexes', doctype.indexes, removed)
  if (unique) patch.unique_together = unique
  if (indexes) patch.indexes = indexes
  return patch
}

// The server's refusal: a unique index over rows that repeat the values

export interface DuplicateGroup {
  /** The repeated value - a list for several columns. */
  value: unknown
  /** Names of the records that repeat it. */
  ids: string[]
}

export interface DuplicateData {
  columns: string[]
  duplicates: DuplicateGroup[]
}

/** The detail of a 409 DUPLICATE_DATA (`{columns, duplicates}`) - `null` for
 *  any other error, or one without it. */
export function duplicateDataOf(code: unknown, details: unknown): DuplicateData | null {
  if (code !== 'DUPLICATE_DATA' || !Array.isArray(details)) return null
  const d = details[0] as Partial<DuplicateData> | undefined
  if (!d || !Array.isArray(d.columns) || !Array.isArray(d.duplicates)) return null
  return {
    columns: d.columns.map(String),
    duplicates: d.duplicates.map((g) => ({
      value: (g as DuplicateGroup).value,
      ids: Array.isArray((g as DuplicateGroup).ids) ? (g as DuplicateGroup).ids.map(String) : [],
    })),
  }
}

/** A repeated value as text - the values of several columns joined. */
export function formatDuplicateValue(value: unknown): string {
  const one = (v: unknown) => (v === null || v === undefined || v === '' ? '∅' : String(v))
  return Array.isArray(value) ? value.map(one).join(' · ') : one(value)
}
