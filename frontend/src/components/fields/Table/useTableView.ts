import { computed, ref, watch } from 'vue'
import type { Row } from './useTableRows'

/** Defaults of the child DocType's grid_page_length / rows_threshold_for_grid_search. */
export const DEFAULT_PAGE_LENGTH = 50
export const DEFAULT_SEARCH_THRESHOLD = 20

interface Options {
  /** Every row, in display order (grouped rows already together). */
  rows: () => Row[]
  /** Whether a row matches the (lower-cased, trimmed) search text. */
  matches: (row: Row, query: string) => boolean
  /** Rows per page; 0 - no pages. null/undefined - the default. */
  pageLength: () => number | null | undefined
  /** A search box above more rows than this; 0 - never. null/undefined - the default. */
  searchThreshold: () => number | null | undefined
}

/**
 * What part of a long child table is on screen: a search over the shown
 * columns and pages of rows. Positions stay those of the whole table.
 */
export function useTableView(opts: Options) {
  const query = ref('')
  const page = ref(0)

  const pageLength = computed(() => opts.pageLength() ?? DEFAULT_PAGE_LENGTH)
  const threshold = computed(() => opts.searchThreshold() ?? DEFAULT_SEARCH_THRESHOLD)

  const showSearch = computed(() => threshold.value > 0 && opts.rows().length > threshold.value)
  const needle = computed(() => (showSearch.value ? query.value.trim().toLowerCase() : ''))
  const isFiltered = computed(() => !!needle.value)

  const positions = computed(() => new Map(opts.rows().map((row, i) => [row.__uid, i + 1])))
  const filtered = computed(() =>
    needle.value ? opts.rows().filter((row) => opts.matches(row, needle.value)) : opts.rows(),
  )

  const pageCount = computed(() =>
    pageLength.value > 0 ? Math.max(1, Math.ceil(filtered.value.length / pageLength.value)) : 1,
  )
  // A row removed from the last page, a narrower search - stay within the pages.
  watch(pageCount, (count) => {
    if (page.value > count - 1) page.value = count - 1
  })
  watch(needle, () => {
    page.value = 0
  })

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

  /** Show the page with this row (a new row at the end, a duplicated one) - the search cleared. */
  function reveal(uid: string) {
    query.value = ''
    const index = opts.rows().findIndex((r) => r.__uid === uid)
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
