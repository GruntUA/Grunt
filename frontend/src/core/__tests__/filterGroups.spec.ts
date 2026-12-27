import { describe, expect, it } from 'vitest'
import type { ActiveFilter, DocField, ListFilter } from '@/types'
import { conditionsOf, filterText, normalizeFilters, rawToFilters } from '../filterGroups'
import { filtersToRaw } from '../filterOps'

const FIELDS = [
  { fieldname: 'status', label: 'Status', fieldtype: 'Data' },
  { fieldname: 'title', label: 'Title', fieldtype: 'Data' },
  { fieldname: 'qty', label: 'Qty', fieldtype: 'Int' },
  { fieldname: 'due', label: 'Due', fieldtype: 'Date' },
  { fieldname: 'done', label: 'Done', fieldtype: 'Check' },
] as DocField[]

function c(fieldname: string, op: string, value: string): ActiveFilter {
  const f = FIELDS.find((x) => x.fieldname === fieldname)!
  return { fieldname, label: f.label, fieldtype: f.fieldtype, op, value }
}
const any = (...items: ListFilter[]): ListFilter => ({ match: 'any', items })
const all = (...items: ListFilter[]): ListFilter => ({ match: 'all', items })

const open = c('status', '=', 'Open')
const big = c('qty', '>', '5')
const a = c('title', 'like', 'a')
const b = c('title', 'like', 'b')

describe('filter groups', () => {
  it.each<[string, ListFilter[], Record<string, unknown>]>([
    ['conditions', [open, big], { status__eq: 'Open', qty__gt: '5' }],
    ['one key twice', [a, b], { title__ilike: 'a', $and: [{ title__ilike: 'b' }] }],
    ['an OR group', [open, any(big, a)], { status__eq: 'Open', $or: [{ qty__gt: '5' }, { title__ilike: 'a' }] }],
    ['two OR groups', [any(open, big), any(a, b)], {
      $and: [{ $or: [{ status__eq: 'Open' }, { qty__gt: '5' }] }, { $or: [{ title__ilike: 'a' }, { title__ilike: 'b' }] }],
    }],
    ['any of AND groups', [any(all(open, big), all(a, b))], {
      $or: [{ status__eq: 'Open', qty__gt: '5' }, { title__ilike: 'a', $and: [{ title__ilike: 'b' }] }],
    }],
  ])('%s: to the backend and back', (_name, filters, raw) => {
    expect(filtersToRaw(filters)).toEqual(raw)
    expect(rawToFilters(raw, FIELDS)).toEqual(filters)
    expect(rawToFilters(JSON.parse(JSON.stringify(raw)), FIELDS)).toEqual(filters)
  })

  it('reads a group from its JSON (a URL)', () => {
    expect(rawToFilters({ $or: '[{"status":"Open"},{"qty__gt":5}]' }, FIELDS)).toEqual([any(open, big)])
  })

  it.each(['[', '{}', '[]', '[1]', '[{}]', 'null'])('skips a broken group: %s', (text) => {
    expect(rawToFilters({ status: 'Open', $or: text }, FIELDS)).toEqual([open])
  })

  it('drops empty groups, unwraps single ones, merges a group into a parent of its kind', () => {
    expect(normalizeFilters([open, any()])).toEqual([open])
    expect(normalizeFilters([any(big), any(any(a, b), open)])).toEqual([big, any(a, b, open)])
    expect(normalizeFilters([all(open, big), a])).toEqual([open, big, a])
    expect(normalizeFilters([any(all(open, any()))])).toEqual([open])
  })

  it('lists the conditions of every group', () => {
    expect(conditionsOf([open, any(big, all(a, b))])).toEqual([open, big, a, b])
  })

  it('writes a filter as text', () => {
    const t = (k: string) => k
    expect(filterText(open, t, FIELDS)).toBe('Status = Open')
    expect(filterText({ ...open, displayValue: 'Opened' }, t, FIELDS)).toBe('Status = Opened')
    expect(filterText(c('title', 'is set', 'set'), t, FIELDS)).toBe('Title is set')
    expect(filterText(c('title', 'in', 'x,y'), t, FIELDS)).toBe('Title is one of x, y')
    expect(filterText(c('done', '=', '1'), t, FIELDS)).toBe('Done = Yes')
    expect(filterText(c('due', '<', 'today-7'), t, FIELDS)).toBe('Due < today -7')
    expect(filterText(any(open, all(big, a)), t, FIELDS)).toBe('Status = Open or (Qty > 5 and Title contains a)')
  })
})
