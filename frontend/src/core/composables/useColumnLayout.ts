/**
 * How wide the user made the columns of a DocType's list, and how many of the
 * first ones stay in place when the list scrolls sideways.
 */
import { computed, type InjectionKey } from 'vue'
import { useViewSetting } from '@/core/composables/useViewSetting'

export const MIN_COLUMN_WIDTH = 64
const MAX_COLUMN_WIDTH = 1200
const DEFAULT_PINNED = 1

interface StoredLayout {
  /** Column -> px; a column without one is as wide as its content asks. */
  widths: Record<string, number>
  pinned: number
}

function isLayout(v: unknown): v is StoredLayout {
  const layout = v as StoredLayout | null
  return (
    typeof layout === 'object' && layout !== null &&
    Number.isInteger(layout.pinned) && layout.pinned >= 0 &&
    typeof layout.widths === 'object' && layout.widths !== null &&
    Object.values(layout.widths).every((w) => Number.isFinite(w))
  )
}

export function useColumnLayout(doctype: string) {
  const saved = useViewSetting<StoredLayout>(doctype, 'column_layout', `grunt_column_layout_v1_${doctype}`, {
    valid: isLayout,
  })
  const widths = computed(() => saved.value?.widths ?? {})
  const pinned = computed(() => saved.value?.pinned ?? DEFAULT_PINNED)

  function store(next: StoredLayout) {
    const isDefault = next.pinned === DEFAULT_PINNED && !Object.keys(next.widths).length
    saved.value = isDefault ? null : next
  }

  /** `null` - as wide as the content again. */
  function setWidth(key: string, width: number | null) {
    const { [key]: _old, ...rest } = widths.value
    const px = width === null ? null : Math.round(Math.min(MAX_COLUMN_WIDTH, Math.max(MIN_COLUMN_WIDTH, width)))
    store({ widths: px === null ? rest : { ...rest, [key]: px }, pinned: pinned.value })
  }

  /** Pin the first *count* columns; the same count again - none. */
  function togglePinned(count: number) {
    store({ widths: widths.value, pinned: pinned.value === count ? 0 : count })
  }

  function reset() {
    saved.value = null
  }

  return { widths, pinned, setWidth, togglePinned, reset, isCustomized: computed(() => saved.value !== null) }
}

export type ColumnLayout = ReturnType<typeof useColumnLayout>

/** Given by the list page to its tables; without it columns are not resized or pinned. */
export const COLUMN_LAYOUT: InjectionKey<ColumnLayout> = Symbol('columnLayout')

/**
 * The `left` of each pinned column. *widths* - the leading (checkbox) column and
 * the others, as drawn. Nothing is pinned while the table fits; when the pinned
 * ones would take over half of the *viewport*, only the first column is.
 */
export function pinnedOffsets(widths: number[], pinned: number, viewport: number): number[] {
  const total = widths.reduce((sum, w) => sum + w, 0)
  if (!pinned || total <= viewport) return []
  const taken = (count: number) => widths.slice(0, count + 1).reduce((sum, w) => sum + w, 0)
  const count = taken(pinned) > viewport / 2 ? 1 : pinned
  return widths.slice(0, count + 1).map((_, i) => (i ? taken(i - 1) : 0))
}
