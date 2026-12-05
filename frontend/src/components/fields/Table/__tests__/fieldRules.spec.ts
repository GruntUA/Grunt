import { describe, expect, it } from 'vitest'
import { getLocalTimeZone, today } from '@internationalized/date'
import type { DocField } from '@/types'
import { boundDate, cellError, fieldRuleError } from '../useTableCell'

const field = (props: Partial<DocField>) =>
  ({ fieldname: 'f', label: 'F', fieldtype: 'Data', ...props }) as DocField

describe('field rules', () => {
  it('minimum length', () => {
    expect(fieldRuleError(field({ min_length: 3 }), 'ab')).toMatch(/3$/)
    expect(fieldRuleError(field({ min_length: 3 }), 'abc')).toBeNull()
  })

  it('the regex is anchored at the start, as on the server', () => {
    const digits = field({ regex: '\\d{3}' })
    expect(fieldRuleError(digits, 'x123')).not.toBeNull()
    expect(fieldRuleError(digits, '123')).toBeNull()
  })

  it('a date outside an ISO or relative range', () => {
    const born = field({ fieldtype: 'Date', min_date: '2000-01-01', max_date: 'today' })
    const tomorrow = today(getLocalTimeZone()).add({ days: 1 }).toString()
    expect(fieldRuleError(born, '1999-12-31')).not.toBeNull()
    expect(fieldRuleError(born, tomorrow)).not.toBeNull()
    expect(fieldRuleError(born, '2010-05-05')).toBeNull()
    // A Datetime is compared by its day.
    expect(fieldRuleError({ ...born, fieldtype: 'Datetime' }, '2010-05-05T23:00:00')).toBeNull()
  })

  it('bounds: ISO, today±N, anything else ignored', () => {
    expect(boundDate('2026-01-31')).toBe('2026-01-31')
    expect(boundDate('today-30')).toBe(today(getLocalTimeZone()).subtract({ days: 30 }).toString())
    expect(boundDate('yesterday')).toBeNull()
    expect(boundDate('')).toBeNull()
  })

  it('the field message replaces the rule message; an empty value is not checked', () => {
    const edrpou = field({ regex: '^\\d{8}$', validation_message: 'EDRPOU is 8 digits' })
    expect(cellError({ f: '12ab' }, edrpou)).toBe('EDRPOU is 8 digits')
    expect(cellError({ f: '' }, edrpou)).toBeNull()
  })
})
