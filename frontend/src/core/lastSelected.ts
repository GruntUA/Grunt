/**
 * `remember_last_selected_value`: a new document starts with the value the user
 * saved last time in that field. Per user, in this browser - like the other UI
 * memories (last folder, list layouts); a field with a `default` keeps it.
 */
import type { DocType } from '@/types'

const KEY = 'grunt:last-value:'

function key(user: string, doctype: string): string {
  return `${KEY}${user}:${doctype}`
}

function remembered(dt: DocType): string[] {
  return (dt.fields ?? []).filter((f) => f.remember_last_selected_value).map((f) => f.fieldname)
}

function isEmpty(value: unknown): boolean {
  return value === null || value === undefined || value === '' || (Array.isArray(value) && !value.length)
}

function read(user: string, doctype: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(key(user, doctype)) ?? '{}')
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

/** Keep the saved values of the DocType's remembered fields (an empty one is not kept). */
export function rememberLastValues(user: string, dt: DocType | null, doc: Record<string, unknown>): void {
  const fields = dt && user ? remembered(dt) : []
  if (!dt || !fields.length) return
  const values = read(user, dt.name)
  for (const fieldname of fields) {
    if (!isEmpty(doc[fieldname])) values[fieldname] = doc[fieldname]
  }
  try {
    localStorage.setItem(key(user, dt.name), JSON.stringify(values))
  } catch {
    // best-effort, like the other UI memories
  }
}

/** Fill the still-empty remembered fields of a new document (fields with a default excluded). */
export function applyLastValues(user: string, dt: DocType | null, form: Record<string, unknown>): void {
  if (!dt || !user) return
  const fields = (dt.fields ?? []).filter((f) => f.remember_last_selected_value && f.default == null)
  if (!fields.length) return
  const values = read(user, dt.name)
  for (const f of fields) {
    // Own keys only - the stored object comes from storage, not from us.
    if (isEmpty(form[f.fieldname]) && Object.hasOwn(values, f.fieldname) && !isEmpty(values[f.fieldname])) {
      form[f.fieldname] = values[f.fieldname]
    }
  }
}
