import { describe, expect, it } from 'vitest'
import type { ActiveFilter, DocField, FilterGroup, ListFilter } from '@/types'
import { fromDraft, newRow, toDraft, withOp } from '../filterDraft'

const FIELDS = ['a', 'b', 'c'].map((n) => ({ fieldname: n, label: n, fieldtype: 'Data' })) as DocField[]
const c = (fieldname: string): ActiveFilter =>
  ({ fieldname, label: fieldname, fieldtype: 'Data', op: '=', value: '1', displayValue: undefined })
const any = (...items: ListFilter[]): FilterGroup => ({ match: 'any', items })
const all = (...items: ListFilter[]): FilterGroup => ({ match: 'all', items })

describe('filter draft', () => {
  it.each<[string, ListFilter[]]>([
    ['conditions', [c('a'), c('b')]],
    ['a group beside a condition', [c('a'), any(c('b'), c('c'))]],
    ['any of everything', [any(c('a'), all(c('b'), c('c')))]],
    ['a group inside a group', [c('a'), any(c('b'), all(c('a'), c('c')))]],
  ])('%s survives the editor', (_name, filters) => {
    expect(fromDraft(toDraft(filters), FIELDS)).toEqual(filters)
  })

  it('takes "any" at the top from a lone OR group', () => {
    expect(toDraft([any(c('a'), c('b'))])).toMatchObject({ match: 'any', items: [{ fieldname: 'a' }, { fieldname: 'b' }] })
  })

  it('leaves out rows without a value, and the group they leave empty', () => {
    const draft = toDraft([c('a')])
    draft.items.push(newRow(FIELDS[1]), { match: 'any', rows: [newRow(FIELDS[1])], nested: [] })
    expect(fromDraft(draft, FIELDS)).toEqual([c('a')])
  })

  it('keeps a condition on a field the editor does not offer', () => {
    const other = { ...c('created_at'), fieldtype: undefined }
    expect(fromDraft(toDraft([c('a'), other]), FIELDS)).toEqual([c('a'), other])
  })

  it('changes the value with the operator', () => {
    const row = { fieldname: 'a', op: 'in', value: 'x,y', displayValue: 'X, Y' }
    expect(withOp(row, '=')).toEqual({ fieldname: 'a', op: '=', value: 'x', displayValue: '' })
    expect(withOp(row, 'is set')).toMatchObject({ value: 'set', displayValue: '' })
    expect(withOp(withOp(row, 'is set'), '=')).toMatchObject({ value: '' })
  })
})
