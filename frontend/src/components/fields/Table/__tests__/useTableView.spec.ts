import { describe, expect, it } from 'vitest'
import { nextTick, ref } from 'vue'
import { useTableView } from '../useTableView'
import type { Row } from '../useTableRows'

function rowsOf(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => ({ __uid: `r${i + 1}`, item: `Item ${i + 1}` }) as Row)
}

function setup(n: number, pageLength?: number | null, threshold?: number | null) {
  const rows = ref(rowsOf(n))
  const view = useTableView({
    rows: () => rows.value,
    matches: (row, q) => String(row.item).toLowerCase().includes(q),
    pageLength: () => pageLength,
    searchThreshold: () => threshold,
  })
  return { rows, view }
}

describe('useTableView', () => {
  it('shows a short table whole, without a search box', () => {
    const { view } = setup(20)
    expect(view.showSearch.value).toBe(false)
    expect(view.pageCount.value).toBe(1)
    expect(view.shown.value).toHaveLength(20)
    expect(view.isPartial.value).toBe(false)
  })

  it('pages a long table by 50 rows, positions of the whole table', () => {
    const { view } = setup(120)
    expect(view.showSearch.value).toBe(true)
    expect(view.pageCount.value).toBe(3)
    view.next()
    expect(view.shown.value[0].__uid).toBe('r51')
    expect(view.positionOf(view.shown.value[0])).toBe(51)
    expect(view.range.value).toEqual({ from: 51, to: 100, total: 120 })
  })

  it('takes the child DocType settings, 0 turning paging and search off', () => {
    const { view } = setup(30, 10, 5)
    expect(view.pageCount.value).toBe(3)
    expect(view.showSearch.value).toBe(true)
    const off = setup(300, 0, 0).view
    expect(off.pageCount.value).toBe(1)
    expect(off.showSearch.value).toBe(false)
  })

  it('searches all rows and starts again from the first page', async () => {
    const { view } = setup(120)
    view.next()
    view.query.value = ' item 11'
    await nextTick()
    expect(view.page.value).toBe(0)
    expect(view.shown.value.map((r) => r.__uid)).toEqual(['r11', ...Array.from({ length: 10 }, (_, i) => `r${110 + i}`)])
    expect(view.isPartial.value).toBe(true)
  })

  it('stays within the pages when rows go', async () => {
    const { rows, view } = setup(120)
    view.next()
    view.next()
    rows.value = rows.value.slice(0, 60)
    await nextTick()
    expect(view.page.value).toBe(1)
  })

  it('reveals a new row on the last page with the search cleared', () => {
    const { view } = setup(120)
    view.query.value = 'x'
    view.reveal('r120')
    expect(view.query.value).toBe('')
    expect(view.page.value).toBe(2)
  })

  it('merges a drag on one page into the whole order', () => {
    const { rows, view } = setup(60, 50)
    view.next() // r51..r60
    const shown = view.shown.value
    const dragged = [shown[1], shown[0], ...shown.slice(2)]
    const merged = view.mergeOrder(dragged)
    expect(merged).toHaveLength(60)
    expect(merged.slice(0, 50)).toEqual(rows.value.slice(0, 50))
    expect(merged.slice(50, 52).map((r) => r.__uid)).toEqual(['r52', 'r51'])
  })
})
