import { describe, expect, it } from 'vitest'
import {
  fieldChoices, isVisible, nextFreeField, parseParams, renameField, withParam,
} from '../params'

describe('automation step params', () => {
  it('parses stored params - JSON text or an object, else empty', () => {
    expect(parseParams('{"a": 1}')).toEqual({ a: 1 })
    expect(parseParams({ a: 1 })).toEqual({ a: 1 })
    expect(parseParams('[1]')).toEqual({})
    expect(parseParams('not json')).toEqual({})
    expect(parseParams(null)).toEqual({})
  })

  it('shows a param when its depends_on holds', () => {
    const user = { fieldname: 'user', fieldtype: 'Link', depends_on: { assign_to: 'User' } }
    expect(isVisible(user, { assign_to: 'User' })).toBe(true)
    expect(isVisible(user, { assign_to: 'Role' })).toBe(false)
    expect(isVisible({ fieldname: 'x', fieldtype: 'Data' }, {})).toBe(true)
  })

  it('offers value fields, narrowed by fieldtypes', () => {
    const fields = [
      { fieldname: 'sec', fieldtype: 'Section' },
      { fieldname: 'qty', fieldtype: 'Int' },
      { fieldname: 'title', fieldtype: 'Data' },
      { fieldname: 'rows', fieldtype: 'Table' },
    ]
    expect(fieldChoices(fields).map((f) => f.fieldname)).toEqual(['qty', 'title'])
    expect(fieldChoices(fields, ['Int', 'Float']).map((f) => f.fieldname)).toEqual(['qty'])
  })

  it('sets and clears a param', () => {
    expect(withParam({ a: 1 }, 'b', 2)).toEqual({ a: 1, b: 2 })
    expect(withParam({ a: 1 }, 'a', '')).toEqual({})
  })

  it('renames a field in place, never onto one already used', () => {
    const values = { a: 1, b: 2, c: 3 }
    expect(Object.keys(renameField(values, 'b', 'x'))).toEqual(['a', 'x', 'c'])
    expect(renameField(values, 'b', 'c')).toBe(values)
  })

  it('picks the first unused field to add', () => {
    const choices = [{ fieldname: 'a', fieldtype: 'Data' }, { fieldname: 'b', fieldtype: 'Data' }]
    expect(nextFreeField({ a: '' }, choices)).toBe('b')
    expect(nextFreeField({ a: '', b: '' }, choices)).toBeNull()
  })
})
