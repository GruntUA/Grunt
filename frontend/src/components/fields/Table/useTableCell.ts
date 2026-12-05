/**
 * Cell helpers for the Table field - which cells are edited inline, what a
 * read-only cell shows, and per-cell validation (mirrors the backend so the
 * user fixes a row before Save).
 */
import i18n from '@/plugins/i18n'
import type { DocField } from '@/types'
import { getLayoutTypeSet, getStorageClass, getTableInlineTypeSet, isNumericType } from '@/core/fieldRegistry'
import { validateFieldValue } from '@/core/validators'
import { currencyCode, currencyPrecision, formatCurrency } from '@/core/currency'
import { formatValue } from '@/core/formatValue'
import { selectOptionLabel } from '@/lib/selectOptions'
import { parseRelativeDays } from '@/core/relativeDate'
import { formatCalendarDate, localDayISO, todayISO, toCalendarDay } from '@/core/datetime'
import { parseDate } from '@internationalized/date'

const LAYOUT_TYPES = getLayoutTypeSet()

/** Field types edited right in the grid cell (manifest table_inline); the rest only in the row sheet. */
export const INLINE_TYPES = getTableInlineTypeSet()

/** Structural rows (Tab / Section / Column… in a DocField table) hold no data. */
export function isLayoutRow(row: Record<string, unknown>): boolean {
  return LAYOUT_TYPES.has(String(row['fieldtype'] ?? ''))
}

function isEmpty(v: unknown): boolean {
  return v === null || v === undefined || v === ''
}

const t = (key: string): string => i18n.global.t(key)

/** VARCHAR length of a Data column - mirrors the server's column_spec. */
function textLimit(f: DocField): number | null {
  if (f.fieldtype !== 'Data') return f.max_length || null
  return Math.max(64, Math.min(f.max_length || 255, 1000))
}

/**
 * What the field's rules say about a filled-in value - length, format,
 * numeric and date range - mirroring the server (grunt/document/validation.py),
 * or null. The regex is anchored at the start like Python's `re.match`.
 */
export function fieldRuleError(f: DocField, v: unknown): string | null {
  const s = String(v)
  // Characters as Python counts them (code points), not UTF-16 units
  const length = Array.from(s).length
  const limit = textLimit(f)
  if (limit && length > limit) return `${t('Max length')}: ${limit}`
  if (f.min_length && typeof v === 'string' && length < f.min_length) return `${t('Min length')}: ${f.min_length}`
  if (f.regex) {
    try {
      if (!new RegExp(`^(?:${f.regex})`).test(s)) return t('Invalid format')
    } catch {
      /* bad regex in metadata - ignore */
    }
  }
  if (isNumericType(f.fieldtype)) {
    const n = Number(v)
    if (Number.isNaN(n)) return t('Must be a number')
    if (f.min_value != null && n < f.min_value) return `${t('Min')}: ${f.min_value}`
    if (f.max_value != null && n > f.max_value) return `${t('Max')}: ${f.max_value}`
  }
  if (f.min_date || f.max_date) {
    const day = localDayISO(s) ?? s.slice(0, 10)
    const low = boundDate(f.min_date)
    const high = boundDate(f.max_date)
    if (low && day < low) return `${t('Not earlier than')} ${formatBound(low)}`
    if (high && day > high) return `${t('Not later than')} ${formatBound(high)}`
  }
  return null
}

/**
 * A `min_date` / `max_date` as `YYYY-MM-DD`: an ISO date or `today` / `today±N`
 * (today in the site time zone, as on the server); null if neither.
 */
export function boundDate(bound: string | null | undefined): string | null {
  if (!bound) return null
  const days = parseRelativeDays(bound)
  if (days !== null) return parseDate(todayISO()).add({ days }).toString()
  const s = bound.trim()
  return s.length === 10 && toCalendarDay(s) ? s : null
}

function formatBound(iso: string): string {
  return formatCalendarDate(parseDate(iso), { day: '2-digit', month: '2-digit', year: 'numeric' })
}

/**
 * First validation message for a cell, or null. `includeRequired: false`
 * reports only wrong values, not "not filled in yet" - for the row summary
 * and the Add-row gate, so untouched required cells don't cry wolf.
 */
export function cellError(
  row: Record<string, unknown>,
  f: DocField,
  opts: { includeRequired?: boolean } = {},
): string | null {
  if (isLayoutRow(row)) return null
  const v = row[f.fieldname]
  if (isEmpty(v)) return f.required && opts.includeRequired !== false ? t('Required') : null

  return fieldValueError(f, v)
}

/**
 * Error for a filled-in value: the field's rules, then its named validator.
 * The field's `validation_message`, when set, stands in for either - as on
 * the server.
 */
export function fieldValueError(f: DocField, v: unknown): string | null {
  const error = fieldRuleError(f, v) ?? (f.validator ? validateFieldValue(f.validator, v) : null)
  return error && f.validation_message ? t(f.validation_message) : error
}

export function useTableCell() {
  /** Text of a cell that is not edited inline (read-only table, complex type). */
  function cellDisplay(row: Record<string, unknown>, f: DocField): string {
    const v = row[f.fieldname]
    if (isEmpty(v)) return ''
    if (getStorageClass(f.fieldtype) === 'bool') return v ? t('Yes') : t('No')
    if (f.fieldtype === 'Currency') return formatCurrency(v, currencyCode(f, row), currencyPrecision(f))
    if (f.fieldtype === 'Select') return selectOptionLabel(f, v)
    // MultiSelect (a list, or its JSON text): the options' labels, not the raw list.
    const many = Array.isArray(v) ? v : f.fieldtype === 'MultiSelect' ? parseList(v) : null
    if (many) return many.map((x) => selectOptionLabel(f, x)).join(', ')
    const label = row[`${f.fieldname}__label`]
    if (!isEmpty(label)) return String(label)
    return formatValue(f, v)
  }

  return { cellError, cellDisplay }
}

function parseList(v: unknown): unknown[] | null {
  if (typeof v !== 'string') return null
  try {
    const parsed: unknown = JSON.parse(v)
    return Array.isArray(parsed) ? parsed : null
  } catch {
    return null
  }
}
