import { describe, expect, it } from 'vitest'
import { nextTick, ref } from 'vue'
import type { DocField } from '@/types'
import { useTableRows } from '../useTableRows'
import { useTableView } from '../useTableView'
import { compareCells } from '../columnValues'

const FIELDS = {
  item: { fieldname: 'item', fieldtype: 'Data', label: 'Item' },
  qty: { fieldname: 'qty', fieldtype: 'Int', label: 'Qty' },
} as Record<string, DocField>

const text = (row: Record<string, unknown>, fieldname: string) => String(row[fieldname] ?? '')

/** The grid's rows and view wired together as in Table.vue. */
function setup(data: Record<string, unknown>[], groupBy?: string) {
  const model = ref<unknown>(data)
  const table = useTableRows({
    modelValue: () => model.value,
    onChange: (rows) => { model.value = rows },
    blankRow: () => ({ item: null, qty: null }),
    scope: () => view.filtered.value,
  })
  const view = useTableView({
    rows: () => table.rows.value,
    matches: (row, q) => text(row, 'item').toLowerCase().includes(q),
    pageLength: () => 2,
    searchThreshold: () => 1,
    cellText: text,
    compare: (a, b, fieldname) => compareCells(FIELDS[fieldname], a, b, text),
    onArrange: (rows) => table.keepSelected(rows),
    groupOf: groupBy ? (row) => text(row, groupBy) : undefined,
  })
  return { table, view }
}

const items = (rows: Record<string, unknown>[]) => rows.map((r) => r.item)
const DATA = [
  { item: 'b', qty: 10 },
  { item: 'a', qty: 9 },
  { item: 'c', qty: null },
  { item: 'a', qty: 100 },
]

describe('sorting a child table', () => {
  it('orders the view by value, empty cells last both ways, and leaves the rows alone', () => {
    const { table, view } = setup(DATA)
    view.setSort('qty', 'asc')
    expect(view.filtered.value.map((r) => r.qty)).toEqual([9, 10, 100, null])
    view.setSort('qty', 'desc')
    expect(view.filtered.value.map((r) => r.qty)).toEqual([100, 10, 9, null])
    expect(items(table.rows.value)).toEqual(['b', 'a', 'c', 'a'])
    expect(view.positionOf(view.filtered.value[0])).toBe(4)
    view.setSort(null)
    expect(items(view.filtered.value)).toEqual(['b', 'a', 'c', 'a'])
  })

  it('does not move a row while its cell is edited', () => {
    const { table, view } = setup(DATA)
    view.setSort('qty', 'asc')
    table.setCell(view.filtered.value[0].__uid, 'qty', 500)
    expect(view.filtered.value.map((r) => r.qty)).toEqual([500, 10, 100, null])
  })

  it('sorts within the groups', () => {
    const { view } = setup([
      { item: 'x', qty: 2 }, { item: 'x', qty: 1 }, { item: 'a', qty: 4 }, { item: 'a', qty: 3 },
    ], 'item')
    view.setSort('qty', 'asc')
    expect(view.filtered.value.map((r) => r.qty)).toEqual([1, 2, 3, 4])
  })
})

describe('filtering a child table', () => {
  it('shows the rows with any of the chosen values, on every filtered column', () => {
    const { view } = setup(DATA)
    view.setFilter('item', ['a', 'c'])
    expect(items(view.filtered.value)).toEqual(['a', 'c', 'a'])
    view.setFilter('qty', [''])
    expect(items(view.filtered.value)).toEqual(['c'])
    view.setFilter('item', [])
    expect(view.filters.value).toEqual({ qty: [''] })
  })

  it('keeps an edited row and a new one in sight', () => {
    const { table, view } = setup(DATA)
    view.setFilter('item', ['c'])
    table.setCell(view.filtered.value[0].__uid, 'item', 'z')
    const added = table.add()
    expect(items(view.filtered.value)).toEqual(['z', null])
    view.reveal(added.__uid)
    expect(view.filters.value).toEqual({ item: ['c'] }) // in sight already - nothing to clear
  })

  it('reveals a hidden row by clearing the filter', () => {
    const { table, view } = setup(DATA)
    view.setFilter('item', ['c'])
    view.reveal(table.rows.value[3].__uid)
    expect(view.filters.value).toEqual({})
    expect(view.page.value).toBe(1)
  })
})

describe('selection in a filtered table', () => {
  it('select-all takes the matching rows only, on every page', () => {
    const { table, view } = setup([...DATA, { item: 'a', qty: 1 }])
    view.query.value = 'a'
    table.toggleAll()
    expect(table.selected.value.size).toBe(3)
    expect(table.headerCheck.value).toBe(true)
    table.removeSelected()
    expect(items(table.rows.value)).toEqual(['b', 'c'])
  })

  it('a row the filter hides is no longer selected', async () => {
    const { table, view } = setup(DATA)
    table.toggleAll()
    view.setFilter('item', ['b'])
    await nextTick()
    expect(table.selectedNames.value).toHaveLength(1)
    view.clear()
    await nextTick()
    expect(table.selectedNames.value).toHaveLength(1)
  })
})
