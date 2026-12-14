import { afterEach, describe, expect, it } from 'vitest'
import { parseDate } from '@internationalized/date'
import type { DocField } from '@/types'
import { siteConfigState } from '@/core/composables/useSiteConfig'
import { todayISO } from '@/core/datetime'
import { boundDate, cellError, fieldRuleError, fieldValueError } from '../useTableCell'

const today = () => parseDate(todayISO())
const savedZone = siteConfigState().timezone
afterEach(() => {
  siteConfigState().timezone = savedZone
})

const field = (props: Partial<DocField>) =>
  ({ fieldname: 'f', label: 'F', fieldtype: 'Data', ...props }) as DocField

describe('field rules', () => {
  it('minimum length', () => {
    expect(fieldRuleError(field({ min_length: 3 }), 'ab')).toMatch(/3$/)
    expect(fieldRuleError(field({ min_length: 3 }), 'abc')).toBeNull()
    // Characters counted as on the server, not UTF-16 units
    expect(fieldRuleError(field({ min_length: 2 }), '😀')).not.toBeNull()
  })

  it('the regex is anchored at the start, as on the server', () => {
    const digits = field({ regex: '\\d{3}' })
    expect(fieldRuleError(digits, 'x123')).not.toBeNull()
    expect(fieldRuleError(digits, '123')).toBeNull()
  })

  it('a date outside an ISO or relative range', () => {
    const born = field({ fieldtype: 'Date', min_date: '2000-01-01', max_date: 'today' })
    const tomorrow = today().add({ days: 1 }).toString()
    expect(fieldRuleError(born, '1999-12-31')).not.toBeNull()
    expect(fieldRuleError(born, tomorrow)).not.toBeNull()
    expect(fieldRuleError(born, '2010-05-05')).toBeNull()
    // A Datetime is compared by its day.
    expect(fieldRuleError({ ...born, fieldtype: 'Datetime' }, '2010-05-05T23:00:00')).toBeNull()
  })

  it('a Datetime is compared by its day in the site time zone', () => {
    siteConfigState().timezone = 'Europe/Kyiv'
    // 22:30 UTC on Jan 1 is already Jan 2 in Kyiv
    const late = '2026-01-01T22:30:00Z'
    expect(fieldRuleError(field({ fieldtype: 'Datetime', max_date: '2026-01-01' }), late)).not.toBeNull()
    expect(fieldRuleError(field({ fieldtype: 'Datetime', min_date: '2026-01-02' }), late)).toBeNull()
  })

  it('bounds: ISO, today±N, anything else ignored', () => {
    expect(boundDate('2026-01-31')).toBe('2026-01-31')
    expect(boundDate('today-30')).toBe(today().subtract({ days: 30 }).toString())
    expect(boundDate('yesterday')).toBeNull()
    expect(boundDate('2026-02-30')).toBeNull()
    expect(boundDate('2026-1-5')).toBeNull()
    expect(boundDate('')).toBeNull()
  })

  it('the field message replaces the rule message; an empty value is not checked', () => {
    const edrpou = field({ regex: '^\\d{8}$', validation_message: 'EDRPOU is 8 digits' })
    expect(cellError({ f: '12ab' }, edrpou)).toBe('EDRPOU is 8 digits')
    expect(cellError({ f: '' }, edrpou)).toBeNull()
    // ...and the named validator's message too
    const mail = field({ validator: 'email', validation_message: 'Work email please' })
    expect(fieldValueError(mail, 'not-an-email')).toBe('Work email please')
  })
})
