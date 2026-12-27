<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, inject, nextTick, ref, shallowRef, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { ChevronUp, ChevronDown, ArrowUpDown } from '@lucide/vue'
import type { DocField, DocTypeStatusConfig, PaginationMeta } from '@/types'
import { systemListFields, type ListColumn } from '@/core/composables/useListColumns'
import { COLUMN_LAYOUT, pinnedOffsets } from '@/core/composables/useColumnLayout'
import { getListCell } from '@/core/listCellRegistry'
import { getListInlineTypeSet, getStorageClass, hasTrait } from '@/core/fieldRegistry'
import { useAuthStore } from '@/stores/auth'
import { Checkbox } from '@/components/ui/checkbox'
import { Table, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { TableBody, TableCell } from '@/components/ui/table'
import ListEmptyState from '@/components/views/ListEmptyState.vue'
import { useListBadges } from '@/core/composables/useListBadges'
import ListRowMeta from '@/components/views/list/ListRowMeta.vue'

const { t } = useI18n()
const props = defineProps<{
  columns: ListColumn[]
  rows: Record<string, unknown>[]
  fields: DocField[]
  rowLinkBase?: string
  isLoading: boolean
  sortKey: string
  sortOrder: 'asc' | 'desc'
  selectedIds: string[]
  statusConfig?: DocTypeStatusConfig | null
  hideHeader?: boolean
  hideBody?: boolean
  meta?: Pick<PaginationMeta, 'unavailable' | 'unavailable_message'>
  /** Set for DocType lists: adds the trailing system column (age · comments · like). */
  doctype?: string
  /** One of several tables whose columns must line up: widths don't depend on the content. */
  aligned?: boolean
  /** Keep the first columns in place (COLUMN_LAYOUT) while the parent element scrolls sideways. */
  pinnable?: boolean
}>()

const emit = defineEmits<{
  sort: [key: string]
  select: [id: string]
  selectAll: []
  rowClick: [row: Record<string, unknown>]
  inlineUpdate: [rowId: string, field: string, value: string]
}>()


function getRowDocId(row: Record<string, unknown>): string | null {
  const raw = row.id ?? row.name
  if (raw === null || raw === undefined) return null
  const normalized = String(raw)
  return normalized.length > 0 ? normalized : null
}

// Trailing system column
const showMeta = computed(() => !!props.doctype)
const { badges, toggleLike } = useListBadges(
  () => (props.hideBody ? undefined : props.doctype),
  () => props.rows.map(r => getRowDocId(r)).filter((id): id is string => !!id),
)
const colCount = computed(() => props.columns.length + 1 + (showMeta.value ? 1 : 0))

// Column widths and pinned columns, when the page keeps them for the user
const layout = inject(COLUMN_LAYOUT, null)
const root = ref<{ $el?: HTMLElement } | null>(null)
const headCells = shallowRef<HTMLElement[]>([])
/** `left` of the checkbox column and of each pinned one; empty - none is pinned. */
const offsets = ref<number[]>([])

const ALIGNED_WIDTH = 96
const widthOf = (col: ListColumn): number | undefined => layout?.widths.value[col.key]

/**
 * Aligned tables share the room equally among the columns without a width, and
 * scroll once those get too narrow. Otherwise the table is as wide as its
 * columns when each has a width - stretched, it would not keep them.
 */
const META_WIDTH = 160
const tableMinWidth = computed(() => {
  const columns = props.columns.reduce((sum, c) => sum + (widthOf(c) ?? ALIGNED_WIDTH), 0)
  return `${48 + columns + (showMeta.value ? META_WIDTH : 0)}px`
})
const tableClass = computed(() => {
  if (props.aligned) return 'table-fixed min-w-(--table-min-width)'
  return props.columns.length && props.columns.every((c) => widthOf(c)) ? 'w-auto' : ''
})
const metaStyle = computed(() => (props.aligned ? { width: `${META_WIDTH}px` } : undefined))

/** Style of cell *index*: 0 - the checkbox, then the columns. */
function cellStyle(index: number) {
  const col = index ? props.columns[index - 1] : undefined
  const width = col && widthOf(col)
  const left = offsets.value[index]
  return {
    ...(!col && { width: '3rem' }),
    ...(width && { width: `${width}px`, minWidth: `${width}px`, maxWidth: `${width}px` }),
    ...(left !== undefined && { left: `${left}px` }),
  }
}

function pinClass(index: number, selected = false): string {
  if (offsets.value[index] === undefined) return 'relative'
  const edge = index === offsets.value.length - 1 ? 'shadow-[inset_-1px_0_0_var(--border)]' : ''
  // Opaque, in the colours of the row: the other cells pass underneath.
  const tint = selected
    ? 'bg-[color-mix(in_oklab,var(--primary)_5%,var(--card))] group-hover/row:bg-[color-mix(in_oklab,var(--primary)_10%,var(--card))]'
    : 'bg-card group-hover/row:bg-[color-mix(in_oklab,var(--primary)_5%,var(--card))]'
  return `sticky z-[1] ${tint} ${edge}`
}

function measure() {
  const scroller = root.value?.$el?.parentElement
  if (!props.pinnable || !layout || !scroller) return
  const widths = headCells.value.map((th) => th.offsetWidth)
  offsets.value = pinnedOffsets(widths, Math.min(layout.pinned.value, props.columns.length), scroller.clientWidth)
}
watch(
  [root, () => props.columns, () => layout?.pinned.value],
  () => {
    if (props.pinnable) headCells.value = [...(root.value?.$el?.querySelectorAll<HTMLElement>('thead th') ?? [])]
    measure()
  },
  { flush: 'post', immediate: true },
)
useResizeObserver(headCells, measure)
useResizeObserver(() => (props.pinnable ? root.value?.$el?.parentElement : null), measure)

// Dragging a heading's edge
let drag: { key: string; startX: number; startWidth: number } | null = null

function startResize(event: PointerEvent, key: string) {
  const th = (event.currentTarget as HTMLElement).closest('th')
  if (event.button !== 0 || !th) return
  drag = { key, startX: event.clientX, startWidth: th.offsetWidth }
  ;(event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId)
}

function resize(event: PointerEvent) {
  if (drag) layout?.setWidth(drag.key, drag.startWidth + event.clientX - drag.startX)
}

function endResize() {
  drag = null
}

// Seen / unseen (track_seen)
// `_seen` is only present in the row when the DocType opts into track_seen and
// the list query requested it. Without it every row is "off" - untouched styling.
const auth = useAuthStore()
const currentUser = computed(() => auth.user?.id ?? '')

function seenState(row: Record<string, unknown>): 'off' | 'seen' | 'unseen' {
  const seen = row._seen
  if (!Array.isArray(seen)) return 'off'
  return seen.includes(currentUser.value) ? 'seen' : 'unseen'
}

/** First-column (title) class - dim once the current user has opened the row. */
function firstColClass(row: Record<string, unknown>, key: string): string {
  const type = getFieldType(key)
  if (hasTrait(type, 'file') || getStorageClass(type) === 'bool') return ''
  switch (seenState(row)) {
    case 'seen':
      return 'font-normal text-muted-foreground hover:underline'
    case 'unseen':
      return 'font-semibold text-foreground hover:underline'
    default:
      return 'font-semibold text-primary hover:underline'
  }
}

// Inline editing
interface InlineEdit { rowId: string; field: string; value: string }
const inlineEdit = ref<InlineEdit | null>(null)
// shadcn <Input> renders a bare <input> as its root, so the component
// instance's $el is the DOM node we focus.
const inlineInput = ref<{ $el?: HTMLInputElement } | null>(null)

const INLINE_TYPES = getListInlineTypeSet()

function isEditing(rowId: string, field: string) {
  return inlineEdit.value?.rowId === rowId && inlineEdit.value?.field === field
}

async function startEdit(row: any, field: string, fieldtype: string) {
  if (!INLINE_TYPES.has(fieldtype) || props.fields.find(f => f.fieldname === field)?.read_only) return
  inlineEdit.value = { rowId: String(row.id ?? row.name ?? ''), field, value: String(row[field] ?? '') }
  await nextTick()
  inlineInput.value?.$el?.focus()
}

function commitEdit() {
  if (!inlineEdit.value) return
  emit('inlineUpdate', inlineEdit.value.rowId, inlineEdit.value.field, inlineEdit.value.value)
  inlineEdit.value = null
}

function cancelEdit() {
  inlineEdit.value = null
}

// Helpers

const fieldMap = computed(() => {
  const m: Record<string, DocField> = {}
  for (const f of [...systemListFields(), ...props.fields]) m[f.fieldname] = f
  return m
})

function getFieldType(key: string): string {
  return fieldMap.value[key]?.fieldtype ?? 'Data'
}

function colField(col: ListColumn): DocField {
  return fieldMap.value[col.key] ?? ({ fieldname: col.key, fieldtype: 'Data', label: col.label } as DocField)
}

function colCell(col: ListColumn) {
  return getListCell(colField(col).fieldtype)
}

function rowHref(row: Record<string, unknown>): string | null {
  if (!props.rowLinkBase) return null
  const id = getRowDocId(row)
  if (!id) return null
  return `${props.rowLinkBase}/${encodeURIComponent(id)}`
}

function onRowAnchorClick(event: MouseEvent, row: Record<string, unknown>) {
  if (event.button !== 0) return
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  emit('rowClick', row)
}

/** Header checkbox: every row of this page ticked, some of them, or none. */
function isAllSelected(): boolean | 'indeterminate' {
  const ticked = props.rows.filter((row) => isRowSelected(row)).length
  if (ticked && ticked === props.rows.length) return true
  return ticked ? 'indeterminate' : false
}

function isRowSelected(row: Record<string, unknown>): boolean {
  return props.selectedIds.includes(getRowDocId(row) ?? '')
}
</script>

<template>
  <Table ref="root" :class="tableClass" :style="{ '--table-min-width': tableMinWidth }">
    <TableHeader v-if="!hideHeader">
      <TableRow class="hover:bg-transparent border-0">
        <TableHead :style="cellStyle(0)" class="px-3 py-2.5 border-b border-border/40" :class="pinClass(0)">
          <div class="flex items-center justify-center w-full">
            <Checkbox :model-value="isAllSelected()" @update:model-value="emit('selectAll')" />
          </div>
        </TableHead>
        <TableHead v-for="(col, ci) in columns" :key="col.key" :data-column="col.key" :style="cellStyle(ci + 1)"
          class="px-3 py-2.5 font-semibold border-b border-border/40 text-left transition-colors"
          :class="[
            pinClass(ci + 1),
            sortKey === col.key ? 'text-foreground' : 'text-muted-foreground hover:text-foreground/80',
          ]"
          :role="col.sortable ? 'button' : undefined" @click="col.sortable && emit('sort', col.key)">
          <span class="inline-flex max-w-full items-center gap-1" :class="col.sortable && 'cursor-pointer select-none'">
            <span class="truncate" :title="aligned || widthOf(col) ? col.label : undefined">{{ col.label }}</span>
            <template v-if="col.sortable">
              <ChevronUp v-if="sortKey === col.key && sortOrder === 'asc'" class="size-3" />
              <ChevronDown v-else-if="sortKey === col.key" class="size-3" />
              <ArrowUpDown v-else class="size-3 opacity-40" />
            </template>
          </span>
          <span v-if="layout" data-slot="column-resizer" aria-hidden="true"
            class="absolute inset-y-0 right-0 w-2 cursor-col-resize touch-none border-r-2 border-transparent hover:border-primary active:border-primary"
            :title="t('Drag to resize, double-click for automatic width')"
            @pointerdown.stop.prevent="startResize($event, col.key)" @pointermove="resize"
            @pointerup="endResize" @pointercancel="endResize"
            @click.stop @dblclick.stop="layout.setWidth(col.key, null)" />
        </TableHead>
        <TableHead v-if="showMeta" :style="metaStyle" class="w-px border-b border-border/40 px-3 py-2.5">
          <span class="sr-only">{{ t('Last updated') }}</span>
        </TableHead>
      </TableRow>
    </TableHeader>

    <TableBody v-if="!hideBody">
      <!-- Skeleton loading -->
      <template v-if="isLoading && !rows.length">
        <TableRow v-for="i in 8" :key="i" class="border-b border-border/20 last:border-0">
          <TableCell :colspan="colCount" class="px-3 py-2.5">
            <Skeleton class="h-[1.5rem]" />
          </TableCell>
        </TableRow>
      </template>

      <!-- Empty state -->
      <TableRow v-else-if="!isLoading && !rows.length">
        <TableCell :colspan="colCount" class="border-0 p-0">
          <ListEmptyState class="py-16" :meta="meta" />
        </TableCell>
      </TableRow>

      <!-- Rows -->
      <TableRow v-for="(row, ri) in rows" :key="getRowDocId(row) ?? ri"
        class="group/row cursor-pointer border-b border-border/20 last:border-0 transition-colors hover:bg-primary/5"
        :class="{ 'bg-primary/5 hover:bg-primary/10': isRowSelected(row) }"
        @click="emit('rowClick', row)">
        <TableCell :style="cellStyle(0)" class="px-3 py-2.5 border-b border-border/10" :class="pinClass(0, isRowSelected(row))">
          <div v-if="isRowSelected(row)"
            class="absolute left-0 top-0 bottom-0 w-1 bg-primary rounded-r-full pointer-events-none" />
          <span v-else-if="seenState(row) === 'unseen'"
            class="absolute left-1 top-1/2 -translate-y-1/2 size-1.5 rounded-full bg-primary pointer-events-none"
            :title="t('Unseen')" aria-hidden="true" />
          <div class="flex items-center justify-center w-full">
            <Checkbox :model-value="isRowSelected(row)"
              @update:model-value="() => { const docId = getRowDocId(row); if (docId) emit('select', docId) }"
              @click.stop />
          </div>
        </TableCell>

        <TableCell v-for="(col, ci) in columns" :key="col.key" :style="cellStyle(ci + 1)"
          class="px-3 py-2.5 border-b border-border/10 max-w-xs whitespace-normal wrap-break-word"
          :class="[pinClass(ci + 1, isRowSelected(row)), (aligned || widthOf(col)) && 'overflow-hidden wrap-anywhere']">
          <div @dblclick.stop="ci > 0 && startEdit(row, col.key, getFieldType(col.key))">
            <!-- Inline edit input -->
            <template v-if="isEditing(getRowDocId(row) ?? '', col.key)">
              <Input ref="inlineInput" v-model="inlineEdit!.value" class="h-8 border-primary" @blur="commitEdit"
                @keydown.enter.prevent="commitEdit" @keydown.escape.prevent="cancelEdit" @click.stop />
            </template>

            <!-- Field-type cell renderer (registry) -->
            <template v-else>
              <a v-if="rowHref(row)" :href="rowHref(row)!" class="block"
                :data-preview-doctype="ci === 0 ? doctype : undefined"
                :data-preview-name="ci === 0 ? getRowDocId(row) : undefined"
                :class="ci === 0 ? firstColClass(row, col.key) : (seenState(row) === 'seen' ? 'text-muted-foreground/70' : '')"
                @click.stop="onRowAnchorClick($event, row)">
                <component :is="colCell(col)" :value="row[col.key]" :row="row" :field="colField(col)"
                  :status-config="statusConfig" />
              </a>
              <div v-else
                :class="ci === 0 ? firstColClass(row, col.key) : (seenState(row) === 'seen' ? 'text-muted-foreground/70' : '')">
                <component :is="colCell(col)" :value="row[col.key]" :row="row" :field="colField(col)"
                  :status-config="statusConfig" />
              </div>
            </template>
          </div>
        </TableCell>

        <TableCell v-if="showMeta" :style="metaStyle" class="w-px px-3 py-2.5 border-b border-border/10">
          <ListRowMeta :modified-at="row.modified_at" :badge="badges[getRowDocId(row) ?? '']"
            @like="toggleLike(getRowDocId(row) ?? '')" />
        </TableCell>
      </TableRow>
    </TableBody>
  </Table>
</template>
