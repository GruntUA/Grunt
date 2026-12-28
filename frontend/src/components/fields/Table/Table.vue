<script setup lang="ts">
import { computed, provide, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { tn } from '@/plugins/i18n'
import { VueDraggable } from 'vue-draggable-plus'
import {
  ChevronLeft,
  ChevronRight,
  Copy,
  GripVertical,
  PanelRightOpen,
  PencilLine,
  Plus,
  Search,
  Trash2,
  TriangleAlert,
  X,
} from '@lucide/vue'
import type { DocField, DocType } from '@/types'
import { ANY_DOCTYPE } from '@/core/api/viewSettings'
import { useDocTypeStore } from '@/stores/doctype'
import { resolveAppearance, resolveFieldComponent } from '@/core/fieldAppearances'
import { getAsyncFieldComponent, getLayoutTypeSet } from '@/core/fieldRegistry'
import { toast } from '@/core/composables/useToast'
import QuickEntryDialog from '@/components/views/QuickEntryDialog.vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Card } from '@/components/ui/card'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import SelectListCell from '@/components/fields/Select/ListCell.vue'
import { STATUS_CONFIG, statusConfigOf } from '@/core/status'
import { useViewSetting } from '@/core/composables/useViewSetting'
import TableColumnMenu from './TableColumnMenu.vue'
import TableColumnPicker from './TableColumnPicker.vue'
import TableRowActions from './TableRowActions.vue'
import TableRowSheet from './TableRowSheet.vue'
import { PARENT_DOC } from './parentDoc'
import { useCardLayout } from '@/components/views/list/useCardLayout'
import { INLINE_TYPES, cellError, isLayoutRow, useTableCell } from './useTableCell'
import { columnValues, compareCells, fitsGrid } from './columnValues'
import { useTableRows, type Row } from './useTableRows'
import { useTableView } from './useTableView'

/**
 * Child-table field. Simple columns are edited right in the grid; the full row
 * (every field, including the ones the grid can't show) opens in a side sheet.
 * Rows can be dragged to reorder, selected for bulk actions, and deleted with
 * undo. With `field.group_by` rows are shown under group headings (no reorder).
 * A long table gets a search box and pages - the child DocType's
 * rows_threshold_for_grid_search / grid_page_length (useTableView). A column's
 * heading sorts and filters the view; which columns there are is the user's choice.
 */
const props = defineProps<{
  field: DocField
  modelValue: unknown
  disabled?: boolean
  error?: string
  doc?: Record<string, unknown>
}>()

const emit = defineEmits<{
  'update:modelValue': [value: unknown]
  'selection-change': [rowNames: string[]]
}>()

const { t } = useI18n()
const { cellDisplay } = useTableCell()
const dtStore = useDocTypeStore()
const LAYOUT_TYPES = getLayoutTypeSet()

// Child DocType & columns
const childDocType = ref<DocType | null>(null)
const loading = ref(false)

watch(
  () => props.field.options,
  async (doctype) => {
    if (!doctype) return
    loading.value = true
    try {
      // Through the store: the form's Save check reads the child schema from its cache.
      childDocType.value = await dtStore.get(doctype)
    } catch {
      childDocType.value = null
    } finally {
      loading.value = false
    }
  },
  { immediate: true },
)

const fields = computed(() =>
  (childDocType.value?.fields ?? []).filter((f) => !LAYOUT_TYPES.has(f.fieldtype) && !f.hidden),
)

/** A parent `show_<field>` flag can hide a column. */
const isAllowed = (f: DocField) => !props.doc || props.doc[`show_${f.fieldname}`] !== false

/** in_list_view fields, else every inline-editable field. */
const defaultColumns = computed(() => {
  const listed = fields.value.filter((f) => f.in_list_view && isAllowed(f))
  return listed.length ? listed : fields.value.filter((f) => INLINE_TYPES.has(f.fieldtype))
})
const pickableColumns = computed(() =>
  fields.value.filter((f) => defaultColumns.value.includes(f) || (fitsGrid(f) && isAllowed(f))),
)

// The user's own columns, for every table of this child DocType; null - the default ones.
const childName = props.field.options || ANY_DOCTYPE
const savedColumns = useViewSetting<string[]>(childName, 'grid', `grunt_grid_v1_${childName}`, {
  valid: (v): v is string[] => Array.isArray(v) && v.every((k) => typeof k === 'string'),
})
const columns = computed(() => {
  const picked = pickableColumns.value.filter((f) => savedColumns.value?.includes(f.fieldname))
  return picked.length ? picked : defaultColumns.value
})

/** A (usually hidden) field whose sub-form varies per row - see TableRowSheet. */
const dynamicField = computed(() => childDocType.value?.fields.find((f) => f.dynamic_schema_source))

/** Some fields live only in the row sheet - offer the "open row" action. */
const hasSheetOnlyFields = computed(() =>
  fields.value.some((f) => !columns.value.includes(f) || !INLINE_TYPES.has(f.fieldtype)),
)

function blankRow(): Record<string, unknown> {
  return Object.fromEntries(
    fields.value.map((f) => [f.fieldname, f.default ?? (f.fieldtype === 'Check' ? false : null)]),
  )
}

// Rows
const table = useTableRows({
  modelValue: () => props.modelValue,
  onChange: (rows) => emit('update:modelValue', rows),
  blankRow,
  scope: () => view.filtered.value,
})
const { rows, selected, headerCheck } = table

watch(table.selectedNames, (names) => emit('selection-change', names))

function isInline(row: Row, f: DocField): boolean {
  return !props.disabled && !f.read_only && !isLayoutRow(row) && INLINE_TYPES.has(f.fieldtype)
}

/** "Loud" errors only - a wrong value, not a required cell that is still empty. */
function rowHasError(row: Row): boolean {
  return fields.value.some((f) => cellError(row, f, { includeRequired: false }) !== null)
}
const invalidCount = computed(() => rows.value.filter(rowHasError).length)

// Don't pile up half-filled rows: finish (fix) the last one before adding more.
const canAddRow = computed(() => {
  const last = rows.value[rows.value.length - 1]
  return !last || !rowHasError(last)
})

// The child DocType's status field shows as a coloured badge, like in lists.
const statusConfig = computed(() => statusConfigOf(childDocType.value))
provide(STATUS_CONFIG, statusConfig)
// Row editors that need the document holding the table (PARENT_DOC).
provide(PARENT_DOC, computed(() => props.doc))

// Grouping (field.group_by)
const groupBy = computed(() => props.field.group_by || null)

function groupLabel(row: Row): string {
  const gf = groupBy.value
  const value = gf ? row[gf] : null
  if (!gf || value === null || value === undefined || value === '') return ''
  const def = fields.value.find((f) => f.fieldname === gf)
  if (def?.fieldtype === 'Check') return value ? t('Yes') : t('No')
  const label = row[`${gf}__label`]
  if (label === '') return '' // explicitly unlabelled group - no heading
  return String(label ?? value)
}

type Item =
  | { kind: 'group'; key: string; label: string }
  | { kind: 'row'; key: string; row: Row; position: number }

/** Rows in display order; groups keep the order of their first row. */
const orderedRows = computed<Row[]>(() => {
  const gf = groupBy.value
  if (!gf) return rows.value
  const groups = new Map<string, Row[]>()
  for (const row of rows.value) {
    const key = String(row[gf] ?? '')
    groups.set(key, [...(groups.get(key) ?? []), row])
  }
  return [...groups.values()].flat()
})

// Search over the shown columns and pages of a long table.
function rowMatches(row: Row, query: string): boolean {
  return columns.value.some((f) =>
    [cellDisplay(row, f), row[f.fieldname]].some(
      (v) => v !== null && v !== undefined && String(v).toLowerCase().includes(query),
    ),
  )
}
function cellText(row: Record<string, unknown>, fieldname: string): string {
  const f = fields.value.find((x) => x.fieldname === fieldname)
  return f ? cellDisplay(row, f) : ''
}
const view = useTableView({
  rows: () => orderedRows.value,
  matches: rowMatches,
  pageLength: () => childDocType.value?.grid_page_length,
  searchThreshold: () => childDocType.value?.rows_threshold_for_grid_search,
  cellText,
  compare: (a, b, name) => compareCells(fields.value.find((f) => f.fieldname === name), a, b, cellText),
  groupOf: (row) => (groupBy.value ? String(row[groupBy.value] ?? '') : ''),
  onArrange: (matching) => table.keepSelected(matching),
})
const hasColumnFilters = computed(() => Object.keys(view.filters.value).length > 0)

watch(columns, (list) => view.dropColumnsExcept(list.map((f) => f.fieldname)))
// The form shows another document: its rows are not the ones that were filtered.
watch(() => props.doc?.name, () => view.reset())

function sortDir(f: DocField) {
  return view.sort.value?.field === f.fieldname ? view.sort.value.dir : null
}
const ARIA_SORT = { asc: 'ascending', desc: 'descending' } as const

/** The rows on screen, a group heading wherever a group starts (also atop a page). */
const items = computed<Item[]>(() => {
  const gf = groupBy.value
  const out: Item[] = []
  let lastKey: string | null = null
  for (const row of view.shown.value) {
    if (gf) {
      const key = String(row[gf] ?? '')
      if (key !== lastKey) {
        lastKey = key
        const label = groupLabel(row)
        if (label) out.push({ kind: 'group', key: `group:${key}`, label })
      }
    }
    out.push({ kind: 'row', key: row.__uid, row, position: view.positionOf(row) })
  }
  return out
})

const canReorder = computed(() => !props.disabled && !groupBy.value && !view.sort.value)

// Dragging within a page or a search result moves rows among the places
// the rows on screen had - the rest of the table stays put.
const draggableItems = computed({
  get: () => items.value,
  set: (next: Item[]) =>
    table.reorder(view.mergeOrder(next.flatMap((item) => (item.kind === 'row' ? [item.row] : [])))),
})

/** Room an inline editor needs to stay usable (the table scrolls sideways). */
const CELL_WIDTH: Record<string, string> = {
  Check: 'w-12',
  Int: 'min-w-24',
  Float: 'min-w-28',
  Currency: 'min-w-32',
  Time: 'min-w-28',
  Select: 'min-w-36',
  Date: 'min-w-40',
  Datetime: 'min-w-52',
  Link: 'min-w-56',
  Text: 'min-w-64 whitespace-normal',
  LongText: 'min-w-64 whitespace-normal',
}

const colSpan = computed(() => columns.value.length + (props.disabled ? 2 : 3))

// Row actions
function addRow() {
  if (!canAddRow.value) return
  const row = table.add()
  view.reveal(row.__uid)
  // A required field the grid can't edit -> go straight to the full form.
  if (fields.value.some((f) => f.required && !(columns.value.includes(f) && INLINE_TYPES.has(f.fieldtype)))) {
    openRow(row.__uid)
  }
}

// Phones: one card per row, edited in the row sheet - the grid is too wide.
const isCards = useCardLayout()
const titleColumn = computed(() => columns.value.find((f) => f.fieldname !== statusConfig.value?.field) ?? null)
const detailColumns = computed(() =>
  columns.value.filter((f) => f !== titleColumn.value && f.fieldname !== statusConfig.value?.field),
)
function rowError(row: Row): string {
  return fields.value.map((f) => cellError(row, f)).find(Boolean) ?? ''
}

function deleteRows(count: number) {
  if (!count) return
  const message = tn('Row deleted', '{n} rows deleted', count)
  toast.info(message, t('Deleted'), { action: { label: t('Undo'), onClick: table.undoRemove } })
}

// Row sheet
const editingUid = ref<string | null>(null)
const editingRow = computed(() => rows.value.find((r) => r.__uid === editingUid.value) ?? null)

function openRow(uid: string) {
  editingUid.value = uid
}

function saveRow(data: Record<string, unknown>) {
  if (editingUid.value) table.replace(editingUid.value, data)
  editingUid.value = null
}

// Quick entry for "+ Create" in Link fields (grid cell or row sheet)
const quickEntry = ref<{ doctype: DocType; preset: Record<string, unknown>; apply: (name: string) => void } | null>(null)

async function createLinked(doctype: string, preset: string, apply: (name: string) => void) {
  const dt = await dtStore.get(doctype)
  if (dt) quickEntry.value = { doctype: dt, preset: preset ? { name: preset } : {}, apply }
}

function cellListeners(row: Row, f: DocField) {
  const listeners: Record<string, (...args: never[]) => void> = {
    'update:modelValue': (value: unknown) => table.setCell(row.__uid, f.fieldname, value),
  }
  if (f.fieldtype === 'Link') {
    listeners['create-new'] = (doctype: string, preset: string) =>
      createLinked(doctype, preset, (name) => table.setCell(row.__uid, f.fieldname, name))
  }
  return listeners
}

// Bulk: set one column on every selected row
const bulkOpen = ref(false)
const bulkFieldname = ref<string>('')
const bulkValue = ref<unknown>(null)
const bulkColumns = computed(() => columns.value.filter((f) => !f.read_only && INLINE_TYPES.has(f.fieldtype)))
const bulkField = computed(() => bulkColumns.value.find((f) => f.fieldname === bulkFieldname.value) ?? null)

watch(bulkFieldname, () => {
  bulkValue.value = bulkField.value?.fieldtype === 'Check' ? false : null
})

function applyBulk() {
  if (!bulkField.value) return
  table.setSelected(bulkField.value.fieldname, bulkValue.value)
  bulkOpen.value = false
}
</script>

<template>
  <div class="flex flex-col gap-2">
    <div v-if="field.label" class="flex items-center gap-2">
      <span class="font-medium">
        {{ field.label }}<span v-if="field.required" class="text-destructive"> *</span>
      </span>
      <Badge v-if="rows.length" variant="secondary">{{ rows.length }}</Badge>
    </div>

    <div v-if="view.showSearch.value || hasColumnFilters" class="flex flex-wrap items-center gap-2">
      <div v-if="view.showSearch.value" class="relative w-full max-w-xs">
        <Search class="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          v-model="view.query.value"
          type="search"
          class="pl-8"
          :placeholder="t('Search rows')"
          :aria-label="t('Search rows')"
        />
      </div>
      <Button v-if="hasColumnFilters" variant="ghost" size="sm" @click="view.clear()">
        <X /> {{ t('Clear filters') }}
      </Button>
    </div>

    <!-- Phone: cards -->
    <div v-if="isCards" class="flex flex-col gap-2">
      <template v-if="loading && !childDocType">
        <Skeleton v-for="n in 2" :key="n" class="h-20 w-full" />
      </template>
      <p v-else-if="!rows.length" class="rounded-md border py-6 text-center text-muted-foreground">{{ t('No rows') }}</p>
      <p v-else-if="!items.length" class="rounded-md border py-6 text-center text-muted-foreground">{{ hasColumnFilters ? t('No rows match the filter') : t('No rows match the search') }}</p>
      <template v-for="item in items" v-else :key="item.key">
        <p v-if="item.kind === 'group'" class="px-1 pt-1 font-medium text-muted-foreground">{{ item.label }}</p>
        <Card
          v-else
          class="cursor-pointer gap-2 p-3"
          :class="[
            selected.has(item.row.__uid) && 'border-primary bg-primary/5',
            rowHasError(item.row) && 'border-destructive',
            isLayoutRow(item.row) && 'text-muted-foreground',
          ]"
          @click="openRow(item.row.__uid)"
        >
          <div class="flex items-start gap-2">
            <Checkbox
              v-if="!disabled"
              class="mt-0.5"
              :model-value="selected.has(item.row.__uid)"
              :aria-label="t('Select row')"
              @click.stop
              @update:model-value="table.toggle(item.row.__uid)"
            />
            <span class="text-muted-foreground tabular-nums">{{ item.position }}</span>
            <button type="button" class="min-w-0 flex-1 text-left font-medium break-words" @click.stop="openRow(item.row.__uid)">
              {{ (titleColumn && cellDisplay(item.row, titleColumn)) || '—' }}
            </button>
            <SelectListCell
              v-if="statusConfig?.field && item.row[statusConfig.field]"
              :value="item.row[statusConfig.field]"
              :row="item.row"
              :field="columns.find((f) => f.fieldname === statusConfig!.field)!"
              :status-config="statusConfig"
            />
            <TableRowActions
              v-if="!disabled"
              @edit="openRow(item.row.__uid)"
              @duplicate="table.duplicate(item.row.__uid)"
              @insert="table.insert(item.row.__uid, $event)"
              @remove="deleteRows(table.remove(item.row.__uid))"
            />
          </div>
          <dl v-if="detailColumns.length" class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
            <template v-for="f in detailColumns" :key="f.fieldname">
              <template v-if="cellDisplay(item.row, f)">
                <dt class="text-muted-foreground">{{ f.label }}</dt>
                <dd class="min-w-0 break-words">{{ cellDisplay(item.row, f) }}</dd>
              </template>
            </template>
          </dl>
          <p v-if="rowHasError(item.row)" class="text-sm text-destructive">{{ rowError(item.row) }}</p>
        </Card>
      </template>
    </div>

    <div v-else class="rounded-md border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead v-if="!disabled" class="w-10">
              <Checkbox
                :model-value="headerCheck"
                :disabled="!rows.length"
                :aria-label="t('Select all')"
                @update:model-value="table.toggleAll()"
              />
            </TableHead>
            <TableHead class="w-12">#</TableHead>
            <TableHead
              v-for="f in columns"
              :key="f.fieldname"
              :aria-sort="ARIA_SORT[sortDir(f)!]"
            >
              <TableColumnMenu
                :field="f"
                :sort="sortDir(f)"
                :chosen="view.filters.value[f.fieldname] ?? []"
                :values="() => columnValues(f, rows, cellText)"
                @sort="view.setSort($event && f.fieldname, $event ?? undefined)"
                @filter="view.setFilter(f.fieldname, $event)"
              />
            </TableHead>
            <TableHead class="w-px text-right">
              <TableColumnPicker
                :fields="pickableColumns"
                :shown="columns.map((f) => f.fieldname)"
                :customized="savedColumns !== null"
                @change="savedColumns = $event"
              />
            </TableHead>
          </TableRow>
        </TableHeader>

        <TableBody v-if="loading && !childDocType">
          <TableRow v-for="n in 3" :key="n">
            <TableCell :colspan="colSpan"><Skeleton class="h-5 w-full" /></TableCell>
          </TableRow>
        </TableBody>

        <TableBody v-else-if="!rows.length">
          <TableRow>
            <TableCell :colspan="colSpan" class="h-20 text-center text-muted-foreground">
              {{ t('No rows') }}
            </TableCell>
          </TableRow>
        </TableBody>

        <TableBody v-else-if="!items.length">
          <TableRow>
            <TableCell :colspan="colSpan" class="h-20 text-center text-muted-foreground">
              {{ hasColumnFilters ? t('No rows match the filter') : t('No rows match the search') }}
            </TableCell>
          </TableRow>
        </TableBody>

        <VueDraggable
          v-else
          v-model="draggableItems"
          tag="tbody"
          data-slot="table-body"
          class="[&_tr:last-child]:border-0"
          handle=".row-handle"
          draggable=".row-item"
          ghost-class="opacity-40"
          :disabled="!canReorder"
        >
          <template v-for="item in draggableItems" :key="item.key">
            <TableRow v-if="item.kind === 'group'" class="bg-muted/50 hover:bg-muted/50">
              <TableCell :colspan="colSpan" class="font-medium">{{ item.label }}</TableCell>
            </TableRow>

            <TableRow
              v-else
              class="row-item"
              :class="[isLayoutRow(item.row) && 'text-muted-foreground', rowHasError(item.row) && 'bg-destructive/5']"
              :data-state="selected.has(item.row.__uid) ? 'selected' : undefined"
            >
              <TableCell v-if="!disabled">
                <Checkbox
                  :model-value="selected.has(item.row.__uid)"
                  :aria-label="t('Select row')"
                  @update:model-value="table.toggle(item.row.__uid)"
                />
              </TableCell>

              <TableCell class="text-muted-foreground tabular-nums">
                <span class="inline-flex items-center gap-1">
                  <GripVertical v-if="canReorder" class="row-handle size-4 cursor-grab active:cursor-grabbing" />
                  {{ item.position }}
                </span>
              </TableCell>

              <TableCell
                v-for="f in columns"
                :key="f.fieldname"
                :class="[CELL_WIDTH[f.fieldtype] ?? 'min-w-40', !isInline(item.row, f) && 'whitespace-pre-line break-words']"
                :title="cellError(item.row, f) || undefined"
              >
                <Checkbox
                  v-if="f.fieldtype === 'Check' && !resolveAppearance(f, 'cell')"
                  :model-value="!!item.row[f.fieldname]"
                  :disabled="!isInline(item.row, f)"
                  :aria-label="f.label"
                  @update:model-value="table.setCell(item.row.__uid, f.fieldname, $event === true)"
                />
                <component
                  :is="resolveFieldComponent(f, 'cell')"
                  v-else-if="isInline(item.row, f)"
                  :field="f"
                  :model-value="item.row[f.fieldname] ?? null"
                  :doc="item.row"
                  :error="cellError(item.row, f) || undefined"
                  v-on="cellListeners(item.row, f)"
                />
                <SelectListCell
                  v-else-if="statusConfig?.field === f.fieldname"
                  :value="item.row[f.fieldname]"
                  :row="item.row"
                  :field="f"
                  :status-config="statusConfig"
                />
                <span v-else :class="!cellDisplay(item.row, f) && 'text-muted-foreground'">
                  {{ cellDisplay(item.row, f) || '—' }}
                </span>
              </TableCell>

              <TableCell>
                <div class="flex items-center justify-end">
                  <Button
                    v-if="hasSheetOnlyFields || disabled"
                    variant="ghost"
                    size="icon"
                    :title="disabled ? t('View') : t('Edit')"
                    :aria-label="disabled ? t('View') : t('Edit')"
                    @click="openRow(item.row.__uid)"
                  >
                    <PanelRightOpen />
                  </Button>
                  <TableRowActions
                    v-if="!disabled"
                    @edit="openRow(item.row.__uid)"
                    @duplicate="table.duplicate(item.row.__uid)"
                    @insert="table.insert(item.row.__uid, $event)"
                    @remove="deleteRows(table.remove(item.row.__uid))"
                  />
                </div>
              </TableCell>
            </TableRow>
          </template>
        </VueDraggable>
      </Table>
    </div>

    <div v-if="view.isPartial.value && view.range.value.total" class="flex items-center justify-end gap-1 text-muted-foreground">
      <span class="tabular-nums">
        {{ t('{from}–{to} of {total}', { from: view.range.value.from, to: view.range.value.to, total: view.range.value.total }) }}
      </span>
      <template v-if="view.pageCount.value > 1">
        <Button variant="ghost" size="icon" :disabled="view.page.value === 0" :aria-label="t('Previous page')" @click="view.prev()">
          <ChevronLeft />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          :disabled="view.page.value >= view.pageCount.value - 1"
          :aria-label="t('Next page')"
          @click="view.next()"
        >
          <ChevronRight />
        </Button>
      </template>
    </div>

    <div
      v-if="!disabled"
      class="flex flex-wrap items-center gap-2"
      :class="selected.size ? 'sticky bottom-20 z-10 w-fit max-w-full rounded-md border bg-background p-2 shadow-md md:bottom-2' : ''"
    >
      <template v-if="selected.size">
        <span class="text-muted-foreground">
          {{ t('Selected:') }} <span class="font-medium text-foreground tabular-nums">{{ selected.size }}</span>
        </span>
        <Button variant="outline" size="sm" @click="table.duplicateSelected()">
          <Copy /> {{ t('Duplicate') }}
        </Button>
        <Popover v-if="bulkColumns.length" v-model:open="bulkOpen">
          <PopoverTrigger as-child>
            <Button variant="outline" size="sm"><PencilLine /> {{ t('Set value') }}</Button>
          </PopoverTrigger>
          <PopoverContent align="start" class="flex w-72 flex-col gap-3">
            <Select v-model="bulkFieldname">
              <SelectTrigger class="w-full">
                <SelectValue :placeholder="t('Column')" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem v-for="f in bulkColumns" :key="f.fieldname" :value="f.fieldname">
                  {{ f.label }}
                </SelectItem>
              </SelectContent>
            </Select>
            <template v-if="bulkField">
              <Checkbox
                v-if="bulkField.fieldtype === 'Check'"
                :model-value="!!bulkValue"
                :aria-label="bulkField.label"
                @update:model-value="bulkValue = $event === true"
              />
              <component
                :is="getAsyncFieldComponent(bulkField.fieldtype)"
                v-else
                :field="bulkField"
                :model-value="bulkValue"
                @update:model-value="bulkValue = $event"
              />
            </template>
            <Button size="sm" :disabled="!bulkField" @click="applyBulk">
              {{ t('Apply to') }} {{ selected.size }}
            </Button>
          </PopoverContent>
        </Popover>
        <Button variant="outline" size="sm" class="text-destructive" @click="deleteRows(table.removeSelected())">
          <Trash2 /> {{ t('Delete') }}
        </Button>
        <Button variant="ghost" size="icon" :aria-label="t('Clear selection')" @click="table.clearSelection()">
          <X />
        </Button>
      </template>

      <template v-else>
        <Button
          variant="outline"
          size="sm"
          :disabled="!canAddRow"
          :title="canAddRow ? undefined : t('Fill in the current row first')"
          @click="addRow"
        >
          <Plus /> {{ t('Add row') }}
        </Button>
        <span v-if="invalidCount" class="inline-flex items-center gap-1 text-destructive">
          <TriangleAlert class="size-4" />
          {{ tn('{n} row needs attention', '{n} rows need attention', invalidCount) }}
        </span>
      </template>
    </div>

    <TableRowSheet
      :row="editingRow"
      :position="editingRow ? table.indexOf(editingRow.__uid) + 1 : 0"
      :fields="fields"
      :dynamic-field="dynamicField"
      :table-label="field.label || ''"
      :disabled="disabled"
      @close="editingUid = null"
      @save="saveRow"
      @create-new="createLinked"
    />

    <QuickEntryDialog
      v-if="quickEntry"
      :dt="quickEntry.doctype"
      :preset="quickEntry.preset"
      mode="link"
      @saved="(name: string) => { quickEntry?.apply(name); quickEntry = null }"
      @close="quickEntry = null"
    />
  </div>
</template>
