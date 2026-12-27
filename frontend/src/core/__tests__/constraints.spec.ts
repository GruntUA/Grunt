import { describe, it, expect } from 'vitest'
import { constraintFields, duplicateDataOf, formatDuplicateValue, sameEntry } from '@/core/constraints'

const NON_PHYSICAL = new Set(['Section', 'Column', 'Tab', 'Table', 'Button'])

describe('constraintFields', () => {
  it('offers the stored fields only - for a child table also its parent columns', () => {
    const fields = [
      { fieldname: 'sec', label: 'S', fieldtype: 'Section' },
      { fieldname: 'employee', label: 'Employee', fieldtype: 'Data' },
      { fieldname: 'items', label: 'Items', fieldtype: 'Table' },
      { fieldname: 'total', label: 'Total', fieldtype: 'Int', is_virtual: true },
      { fieldname: 'year', label: '', fieldtype: 'Int' },
    ]
    expect(constraintFields({ fields }, NON_PHYSICAL).map((f) => [f.fieldname, f.label])).toEqual([
      ['employee', 'Employee'],
      ['year', 'year'],
    ])
    const child = constraintFields({ fields, is_child: true }, NON_PHYSICAL)
    expect(child.filter((f) => f.parent).map((f) => f.fieldname)).toEqual([
      'parent_doctype',
      'parent_name',
      'parent_field',
    ])
  })
})

describe('sameEntry', () => {
  it('a unique constraint ignores the order, an index does not', () => {
    expect(sameEntry('unique_together', ['a', 'b'], ['b', 'a'])).toBe(true)
    expect(sameEntry('indexes', ['a', 'b'], ['b', 'a'])).toBe(false)
    expect(sameEntry('indexes', ['a', 'b'], ['a', 'b'])).toBe(true)
    expect(sameEntry('unique_together', ['a', 'b'], ['a', 'b', 'c'])).toBe(false)
  })
})

describe('duplicateDataOf', () => {
  it('reads the detail of a 409 DUPLICATE_DATA', () => {
    const details = [{ columns: ['employee', 'year'], duplicates: [{ value: ['A', 2026], ids: ['x', 'y'] }] }]
    expect(duplicateDataOf('DUPLICATE_DATA', details)).toEqual(details[0])
  })

  it('is null for another error or one without the detail', () => {
    expect(duplicateDataOf('CONFLICT', [{ columns: [], duplicates: [] }])).toBeNull()
    expect(duplicateDataOf('DUPLICATE_DATA', [])).toBeNull()
    expect(duplicateDataOf('DUPLICATE_DATA', ['text'])).toBeNull()
  })

  it('formats a value of several columns', () => {
    expect(formatDuplicateValue(['A', 2026, null])).toBe('A · 2026 · ∅')
    expect(formatDuplicateValue('X')).toBe('X')
  })
})
