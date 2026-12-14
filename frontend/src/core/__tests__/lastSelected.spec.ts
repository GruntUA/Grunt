import { beforeEach, describe, expect, it } from 'vitest'
import { applyLastValues, rememberLastValues } from '@/core/lastSelected'
import type { DocType } from '@/types'

const dt = {
  name: 'Order',
  fields: [
    { fieldname: 'company', fieldtype: 'Link', remember_last_selected_value: true },
    { fieldname: 'warehouse', fieldtype: 'Link', remember_last_selected_value: true, default: 'Main' },
    { fieldname: 'note', fieldtype: 'Data' },
  ],
} as unknown as DocType

describe('lastSelected', () => {
  beforeEach(() => localStorage.clear())

  it('fills an empty remembered field of a new document with the last saved value', () => {
    rememberLastValues('u1', dt, { company: 'ACME', warehouse: 'North', note: 'x' })
    const form: Record<string, unknown> = {}
    applyLastValues('u1', dt, form)
    expect(form).toEqual({ company: 'ACME' })
  })

  it('keeps a value already in the form and is per user', () => {
    rememberLastValues('u1', dt, { company: 'ACME' })
    const form: Record<string, unknown> = { company: 'Other' }
    applyLastValues('u1', dt, form)
    expect(form.company).toBe('Other')
    const other: Record<string, unknown> = {}
    applyLastValues('u2', dt, other)
    expect(other).toEqual({})
  })

  it('does not forget a value when the field is saved empty', () => {
    rememberLastValues('u1', dt, { company: 'ACME' })
    rememberLastValues('u1', dt, { company: '' })
    const form: Record<string, unknown> = {}
    applyLastValues('u1', dt, form)
    expect(form.company).toBe('ACME')
  })

  it('ignores a broken stored value', () => {
    localStorage.setItem('grunt:last-value:u1:Order', 'not json')
    const form: Record<string, unknown> = {}
    applyLastValues('u1', dt, form)
    expect(form).toEqual({})
  })
})
