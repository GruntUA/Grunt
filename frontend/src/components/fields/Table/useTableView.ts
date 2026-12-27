import { computed, ref, shallowRef, watch } from 'vue'
import type { Row } from './useTableRows'

/** Defaults of the child DocType's grid_page_length / rows_threshold_for_grid_search. */
export const DEFAULT_PAGE_LENGTH = 50
export const DEFAULT_SEARCH_THRESHOLD = 20

export type SortDir = 'asc' | 'desc'
export interface TableSort { field: string; dir: SortDir }

interface Options {
  /** Every row, in display order (grouped rows already together). */
  rows: () => Row[]
  /** Whether a row matches the (lower-cased, trimmed) search text. */
  matches: (row: Row, query: string) => boolean
  /** Rows per page; 0 - no pages. null/undefined - the default. */
  pageLength: () => number | null | undefined
  /** A search box above more rows than this; 0 - never. null/undefined - the default. */
  searchThreshold: () => number | null | undefined
  /** What a cell shows - the values a column filter picks from. */
  cellText?: (row: Row, fieldname: string) => string
  /** Order of two rows by a column; null - one of the cells is empty (it goes last). */
  compare?: (a: Row, b: Row, fieldname: string) => number | null
  /** The group a row is shown under: sorting stays within it. */
  groupOf?: (row: Row) => string
  /** The search, a filter or the sorting changed: the rows that match now. */
  onArrange?: (rows: Row[]) => void
}

/**
 * What part of a child table is on screen, and in what order: a search over the
 * shown columns, column filters, sorting, pages. Only the view changes -
 * positions and the stored order stay those of the whole table.
 *
 * Rows are matched and sorted when the search, a filter or the sorting changes,
 * not on every edit: a row must not jump away from under the cursor. Rows added
 * since are always shown.
 */
export function useTableView(opts: Options) {
  const query = ref('')
  const page = ref(0)

  const pageLength = computed(() => opts.pageLength() ?? DEFAULT_PAGE_LENGTH)
  const threshold = computed(() => opts.searchThreshold() ?? DEFAULT_SEARCH_THRESHOLD)

  const showSearch = computed(() => threshold.value > 0 && opts.rows().length > threshold.value)
  const needle = computed(() => (showSearch.value ? query.value.trim().toLowerCase() : ''))
  const positions = computed(() => new Map(opts.rows().map((row, i) => [row.__uid, i + 1])))

  const sort = ref<TableSort | null>(null)
  /** Column -> the cell texts to show ('' - empty cells). */
  const filters = ref<Record<string, string[]>>({})
  const isFiltered = computed(() => !!needle.value || Object.keys(filters.value).length > 0)

  /** Row uid -> its place in the view, null - hidden; as of the last change of the view. */
  const places = shallowRef<Map<string, number | null> | null>(null)

  function isMatch(row: Row): boolean {
    if (needle.value && !opts.matches(row, needle.value)) return false
    return Object.entries(filters.value).every(([f, texts]) => texts.includes(opts.cellText?.(row, f) ?? ''))
  }

  function sorted(rows: Row[], { field, dir }: TableSort): Row[] {
    const isBlank = (row: Row) => (opts.cellText?.(row, field) ?? '') === ''
    return [...rows].sort((a, b) => {
      const order = opts.compare?.(a, b, field) ?? null
      if (order === null) return Number(isBlank(a)) - Number(isBlank(b))
      return dir === 'asc' ? order : -order
    })
  }

  function arrange() {
    if (!isFiltered.value && !sort.value) {
      places.value = null
      return
    }
    const matching = opts.rows().filter(isMatch)
    const next = new Map<string, number | null>(opts.rows().map((row) => [row.__uid, null]))
    const inOrder = sort.value ? sorted(matching, sort.value) : matching
    inOrder.forEach((row, i) => next.set(row.__uid, i))
    places.value = next
    opts.onArrange?.(matching)
  }
  watch([needle, filters, sort], arrange, { flush: 'sync' })

  const filtered = computed(() => {
    const at = places.value
    if (!at) return opts.rows()
    const visible = opts.rows().filter((row) => at.get(row.__uid) !== null)
    if (!sort.value) return visible
    const groups = new Map<string, number>()
    const { groupOf } = opts
    if (groupOf) for (const row of opts.rows()) if (!groups.has(groupOf(row))) groups.set(groupOf(row), groups.size)
    const group = (row: Row) => (groupOf ? groups.get(groupOf(row))! : 0)
    const place = (row: Row) => at.get(row.__uid) ?? at.size // a new row - at the end
    return visible.sort((a, b) => group(a) - group(b) || place(a) - place(b))
  })

  function setSort(field: string | null, dir: SortDir = 'asc') {
    sort.value = field ? { field, dir } : null
  }

  function setFilter(fieldname: string, texts: string[]) {
    const { [fieldname]: _old, ...rest } = filters.value
    filters.value = texts.length ? { ...rest, [fieldname]: texts } : rest
  }

  /** Show every row: no search, no column filters. */
  function clear() {
    query.value = ''
    filters.value = {}
  }

  /** The view of another document: as the table is stored. */
  function reset() {
    clear()
    sort.value = null
    page.value = 0
  }

  // A column taken out of the grid must not go on hiding or ordering rows.
  function dropColumnsExcept(fieldnames: string[]) {
    for (const f of Object.keys(filters.value)) if (!fieldnames.includes(f)) setFilter(f, [])
    if (sort.value && !fieldnames.includes(sort.value.field)) sort.value = null
  }

  const pageCount = computed(() =>
    pageLength.value > 0 ? Math.max(1, Math.ceil(filtered.value.length / pageLength.value)) : 1,
  )
  // A row removed from the last page, a narrower search - stay within the pages.
  watch(pageCount, (count) => {
    if (page.value > count - 1) page.value = count - 1
  })
  watch([needle, filters, sort], () => {
    page.value = 0
  }, { flush: 'sync' })

  const shown = computed(() => {
    if (pageCount.value <= 1) return filtered.value
    const start = page.value * pageLength.value
    return filtered.value.slice(start, start + pageLength.value)
  })

  const range = computed(() => {
    const total = filtered.value.length
    if (!total) return { from: 0, to: 0, total }
    const from = pageCount.value <= 1 ? 1 : page.value * pageLength.value + 1
    return { from, to: from + shown.value.length - 1, total }
  })

  /** Only part of the rows is on screen. */
  const isPartial = computed(() => isFiltered.value || pageCount.value > 1)

  function positionOf(row: Row): number {
    return positions.value.get(row.__uid) ?? 0
  }

  /** Show the page with this row; the search and filters are cleared if they hide it. */
  function reveal(uid: string) {
    if (!filtered.value.some((r) => r.__uid === uid)) clear()
    const index = filtered.value.findIndex((r) => r.__uid === uid)
    if (index >= 0 && pageLength.value > 0) page.value = Math.floor(index / pageLength.value)
  }

  /**
   * The whole table after the shown rows were dragged into *next* order: the
   * rows on screen take the places the shown rows had, the others stay put.
   */
  function mergeOrder(next: Row[]): Row[] {
    const all = opts.rows()
    const onScreen = new Set(shown.value.map((r) => r.__uid))
    const queue = [...next]
    return all.map((row) => (onScreen.has(row.__uid) ? (queue.shift() ?? row) : row))
  }

  return {
    query,
    page,
    pageCount,
    showSearch,
    isFiltered,
    isPartial,
    filtered,
    sort,
    filters,
    setSort,
    setFilter,
    clear,
    reset,
    dropColumnsExcept,
    shown,
    range,
    positionOf,
    reveal,
    mergeOrder,
    prev: () => { if (page.value > 0) page.value-- },
    next: () => { if (page.value < pageCount.value - 1) page.value++ },
  }
}

export type TableView = ReturnType<typeof useTableView>
