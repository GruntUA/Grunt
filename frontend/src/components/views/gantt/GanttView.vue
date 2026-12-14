<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { ref, shallowRef, triggerRef, computed, onMounted, watch } from 'vue'
import { useElementSize } from '@vueuse/core'
import {
  getLocalTimeZone,
  isWeekend,
  startOfWeek,
  today,
  type CalendarDate,
} from '@internationalized/date'
import { useRouter } from 'vue-router'
import { docUrl } from '@/core/workspaceUrl'
import type { DocType } from '@/types'
import {
  daysBetween,
  eachDate,
  formatCalendarDate,
  formatMonthYear,
  isoWeek,
  localeTag,
  toCalendarDay,
} from '@/core/datetime'
import { docsApi } from '@/core/api/docs'
import { useToast } from '@/core/composables/useToast'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { ChartGantt, ChevronLeft, ChevronRight, Printer } from '@lucide/vue'
import { ButtonGroup } from '@/components/ui/button-group'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { isDateType } from '@/core/fieldRegistry'
import { statusDotClass } from '@/core/status'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import {
  buildRows,
  overlapFilters,
  periodOf,
  shiftPeriod,
  type GanttPeriod,
  type GanttScale,
} from './ganttLayout'

const { t } = useI18n()

const props = defineProps<{
  doctype: DocType
  workspace?: string
  activeFilters?: unknown[]
  quickFilterValues?: Record<string, string>
  refreshKey?: number
}>()

const router = useRouter()
const toast = useToast()

// Config (the flat gantt_* fields)
const autoDates = computed(() =>
  props.doctype.fields
    .filter((f) => isDateType(f.fieldtype))
    .map((f) => f.fieldname),
)
const startField = computed(() => props.doctype.gantt_start_field || autoDates.value[0] || '')
const endField = computed(() => props.doctype.gantt_end_field || autoDates.value[1] || '')
const titleField = computed(() => props.doctype.gantt_title_field || props.doctype.title_field || 'name')
const progressField = computed(() => props.doctype.gantt_progress_field || '')
const colorField = computed(() => props.doctype.gantt_color_field || '')
const colorMap = computed(() => props.doctype.gantt_color_map || {})
const defaultColor = computed(() => props.doctype.gantt_default_color || '')
const depsField = computed(() => props.doctype.gantt_dependencies_field || '')
// Bars take the status indicator colour (e.g. the leave type) unless the
// Gantt has a colour map of its own.
const statusField = computed(() =>
  props.doctype.status_indicators?.length ? props.doctype.status_field || '' : '',
)

// Group rows by: the DocType's gantt_group_field, or what the user picked here
const GROUP_KEY = `grunt_gantt_group:${props.doctype.name}`
const NO_GROUP = '__none'
const groupOptions = computed(() =>
  props.doctype.fields.filter((f) => f.fieldtype === 'Link' || f.fieldtype === 'Select'),
)
const pickedGroup = ref<string | null>(localStorage.getItem(GROUP_KEY))
const groupField = computed(() => {
  const picked = pickedGroup.value
  if (picked === NO_GROUP) return ''
  if (picked && groupOptions.value.some((f) => f.fieldname === picked)) return picked
  return props.doctype.gantt_group_field || ''
})
function pickGroup(value: unknown) {
  pickedGroup.value = String(value || NO_GROUP)
  localStorage.setItem(GROUP_KEY, pickedGroup.value)
}

const isConfigured = computed(() => !!startField.value && !!endField.value)
const fieldType = (name: string) =>
  props.doctype.fields.find((f) => f.fieldname === name)?.fieldtype ?? 'Date'

// Period: a month, a quarter or a year - only documents overlapping it load
const SCALE_KEY = `grunt_gantt_scale:${props.doctype.name}`
const SCALES: GanttScale[] = ['month', 'quarter', 'year']
const stored = localStorage.getItem(SCALE_KEY) as GanttScale | null
const scale = ref<GanttScale>(stored && SCALES.includes(stored) ? stored : 'quarter')
const period = shallowRef<GanttPeriod>(periodOf(todayDate(), scale.value))

watch(scale, (s) => {
  localStorage.setItem(SCALE_KEY, s)
  const now = todayDate()
  const holdsToday = now.compare(period.value.start) >= 0 && now.compare(period.value.end) <= 0
  period.value = periodOf(holdsToday ? now : period.value.start, s)
})

function shift(steps: number) {
  period.value = shiftPeriod(period.value, scale.value, steps)
}
function goToday() {
  period.value = periodOf(todayDate(), scale.value)
}

const periodLabel = computed(() => {
  const { start } = period.value
  if (scale.value === 'month') return formatMonthYear(start)
  if (scale.value === 'quarter') return t('Q{n} {year}', { n: Math.floor((start.month - 1) / 3) + 1, year: start.year })
  return String(start.year)
})

// Size: the period fills the width, down to a readable minimum per day
const LEFT_COL_W = 256
const MIN_DAY_WIDTH: Record<GanttScale, number> = { month: 24, quarter: 8, year: 2.5 }
const ROW_H = 38
const HEADER_H = 52
const scrollEl = ref<HTMLElement | null>(null)
const { width: viewWidth } = useElementSize(scrollEl)
const totalDays = computed(() => daysBetween(period.value.start, period.value.end) + 1)
const dayWidth = computed(() =>
  Math.max(MIN_DAY_WIDTH[scale.value], (viewWidth.value - LEFT_COL_W) / totalDays.value),
)
const chartWidth = computed(() => totalDays.value * dayWidth.value)

// Data
interface GanttTask {
  id: string
  name: string
  title: string
  start: CalendarDate
  end: CalendarDate
  progress: number
  color: BarColor
  /** The status field's value - the bar's label when its title only repeats the row's. */
  status: string
  deps: string[]
  group: string
  groupLabel: string
}

// shallowRef: CalendarDate is an immutable value - no deep proxies; mutations call triggerRef.
const tasks = shallowRef<GanttTask[]>([])
const isLoading = ref(true)
/** More documents overlap the period than one request returns. */
const truncated = ref<{ shown: number; total: number } | null>(null)
const MAX_TASKS = 500

/** A bar's colour: an inline CSS colour, or classes of a status indicator / the theme. */
interface BarColor { css?: string; className: string; dotClass: string }

function resolveColor(row: Record<string, unknown>): BarColor {
  if (colorField.value) {
    const v = String(row[colorField.value] ?? '')
    if (colorMap.value[v]) return cssColor(colorMap.value[v])
  }
  if (statusField.value) {
    const value = row[statusField.value]
    const indicator = props.doctype.status_indicators?.find((i) => i.value === String(value ?? ''))
    if (indicator) {
      const dot = statusDotClass(indicator.color)
      return { className: `${dot} text-white`, dotClass: dot }
    }
  }
  if (defaultColor.value) return cssColor(defaultColor.value)
  return { className: 'bg-primary text-primary-foreground', dotClass: 'bg-primary' }
}

function cssColor(css: string): BarColor {
  return { css, className: isLight(css) ? 'text-zinc-900' : 'text-white', dotClass: '' }
}

/** A light `#rgb` / `#rrggbb` colour needs dark text on it. */
function isLight(css: string): boolean {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(css.trim())?.[1]
  if (!hex) return false
  const full = hex.length === 3 ? [...hex].map((c) => c + c).join('') : hex
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16))
  return 0.299 * r + 0.587 * g + 0.114 * b > 160
}

/** Legend of the status colours the bars use. */
const legend = computed(() =>
  statusField.value && !colorField.value
    ? (props.doctype.status_indicators ?? []).map((i) => ({ label: i.value, dotClass: statusDotClass(i.color) }))
    : [],
)

let loadSeq = 0
async function load() {
  if (!isConfigured.value) {
    tasks.value = []
    isLoading.value = false
    return
  }
  const seq = ++loadSeq
  isLoading.value = true
  try {
    const wanted = new Set([
      'name',
      startField.value,
      endField.value,
      titleField.value,
      progressField.value,
      colorField.value,
      depsField.value,
      groupField.value,
      statusField.value,
    ])
    wanted.delete('')
    const resp = await docsApi.list(props.doctype.name, {
      filters: (props.activeFilters as never) ?? [],
      quickFilters: props.quickFilterValues ?? {},
      rawFilters: overlapFilters(startField.value, endField.value, period.value),
      fields: [...wanted].join(','),
      per_page: MAX_TASKS,
    })
    if (seq !== loadSeq) return
    const rows = (resp.data ?? []) as Record<string, unknown>[]
    const total = resp.meta?.total ?? rows.length
    truncated.value = total > rows.length ? { shown: rows.length, total } : null
    const out: GanttTask[] = []
    for (const row of rows) {
      const rawStart = row[startField.value]
      const rawEnd = row[endField.value]
      if (!rawStart || !rawEnd) continue
      const start = toCalendarDay(rawStart)
      let end = toCalendarDay(rawEnd)
      if (!start || !end) continue
      if (end.compare(start) < 0) end = start
      const rawProg = progressField.value ? Number(row[progressField.value]) : 0
      const progress = Number.isFinite(rawProg)
        ? Math.max(0, Math.min(100, rawProg <= 1 && rawProg > 0 ? rawProg * 100 : rawProg))
        : 0
      const group = groupField.value ? String(row[groupField.value] ?? '') : ''
      out.push({
        id: String(row.id ?? row.name),
        name: String(row.name),
        title: String(row[titleField.value] || row.name || row.id),
        start,
        end,
        progress,
        color: resolveColor(row),
        status: statusField.value ? String(row[statusField.value] ?? '') : '',
        deps: depsField.value
          ? String(row[depsField.value] ?? '')
              .split(',')
              .map((s) => s.trim())
              .filter(Boolean)
          : [],
        group,
        groupLabel: group ? String(row[`${groupField.value}__label`] || group) : t('No value'),
      })
    }
    tasks.value = out
  } catch (e) {
    console.error('Gantt: failed to load', e)
    toast.error(t('Could not load Gantt chart data'))
  } finally {
    if (seq === loadSeq) isLoading.value = false
  }
}

onMounted(load)
watch(() => props.refreshKey, (_v, old) => { if (old !== undefined) load() })
watch([() => props.activeFilters, () => props.quickFilterValues], load, { deep: true })
// The group field is one of the loaded fields: another one needs a reload.
watch([() => props.doctype.name, period, groupField], load)

// Rows: one per document, or one per group value with its bars in lanes
const rows = computed(() => buildRows(tasks.value, !!groupField.value))
const laneCount = computed(() => rows.value.reduce((n, r) => n + r.laneCount, 0))
const chartHeight = computed(() => Math.max(laneCount.value * ROW_H, ROW_H * 3))

/** Every bar with its lane among all lanes - for the bars and the arrows. */
const bars = computed(() =>
  rows.value.flatMap((row) => row.tasks.map((task, i) => ({ task, lane: row.firstLane + row.lanes[i] }))),
)

function todayDate(): CalendarDate {
  return today(getLocalTimeZone())
}
function xFor(d: CalendarDate): number {
  return daysBetween(period.value.start, d) * dayWidth.value
}
function laneMid(lane: number): number {
  return lane * ROW_H + ROW_H / 2
}

// Header ticks: days of a month, weeks of a quarter, months of a year
interface Tick { x: number; label: string; sub?: string; width: number }
const ticks = computed<Tick[]>(() => {
  const { start, end } = period.value
  if (scale.value === 'month') {
    return eachDate(start, end).map((d) => ({
      x: xFor(d),
      label: String(d.day),
      sub: formatCalendarDate(d, { weekday: 'short' }),
      width: dayWidth.value,
    }))
  }
  if (scale.value === 'quarter') {
    return eachDate(startOfWeek(start, localeTag(), 'mon'), end, { weeks: 1 }).map((d) => ({
      x: xFor(d),
      label: formatCalendarDate(d, { day: 'numeric', month: 'short' }),
      sub: `${t('wk.')}${isoWeek(d)}`,
      width: dayWidth.value * 7,
    }))
  }
  return eachDate(start, end, { months: 1 }).map((d) => ({
    x: xFor(d),
    label: formatCalendarDate(d, { month: 'long' }),
    width: daysBetween(d, d.add({ months: 1 })) * dayWidth.value,
  }))
})

const gridLines = computed(() => ticks.value.map((tick) => tick.x).filter((x) => x >= 0))
const todayX = computed(() => xFor(todayDate()))
const showToday = computed(() => todayX.value >= 0 && todayX.value < chartWidth.value)

const weekendBands = computed(() => {
  if (scale.value !== 'month') return [] as number[]
  return eachDate(period.value.start, period.value.end)
    .filter((d) => isWeekend(d, localeTag()))
    .map((d) => xFor(d))
})

// Dependency arrows
const arrows = computed(() => {
  if (!depsField.value) return [] as { d: string; head: string }[]
  const byName = new Map(bars.value.map((bar) => [bar.task.name, bar]))
  const out: { d: string; head: string }[] = []
  for (const { task, lane } of bars.value) {
    for (const depName of task.deps) {
      const dep = byName.get(depName)
      if (!dep) continue
      const x1 = xFor(dep.task.end) + dayWidth.value
      const y1 = laneMid(dep.lane)
      const x2 = xFor(task.start)
      const y2 = laneMid(lane)
      const midX = Math.max(x1 + 10, x2 - 10)
      out.push({
        d: `M ${x1} ${y1} H ${midX} V ${y2} H ${x2}`,
        head: `M ${x2 - 6} ${y2 - 4} L ${x2} ${y2} L ${x2 - 6} ${y2 + 4}`,
      })
    }
  }
  return out
})

// Drag to reschedule
type DragMode = 'move' | 'resize-start' | 'resize-end'
interface DragState {
  id: string
  mode: DragMode
  originX: number
  deltaDays: number
  raw: { start: unknown; end: unknown }
}
const drag = ref<DragState | null>(null)
const isSaving = ref(false)

function barStyle(task: GanttTask, lane: number) {
  let s = task.start
  let e = task.end
  if (drag.value?.id === task.id) {
    const dd = drag.value.deltaDays
    if (drag.value.mode === 'move') { s = s.add({ days: dd }); e = e.add({ days: dd }) }
    else if (drag.value.mode === 'resize-start') s = s.add({ days: dd })
    else e = e.add({ days: dd })
    if (e.compare(s) < 0) { if (drag.value.mode === 'resize-start') s = e; else e = s }
  }
  // A bar reaching past the period is cut at its edge.
  const left = Math.max(xFor(s), 0)
  const right = Math.min(xFor(e) + dayWidth.value, chartWidth.value)
  return {
    transform: `translateX(${left}px)`,
    width: `${Math.max(right - left, dayWidth.value)}px`,
    top: `${lane * ROW_H + 7}px`,
    ...(task.color.css ? { background: task.color.css } : {}),
  }
}

function onBarPointerDown(e: PointerEvent, task: GanttTask, mode: DragMode) {
  if (e.button !== 0) return
  e.stopPropagation()
  ;(e.target as HTMLElement).setPointerCapture?.(e.pointerId)
  drag.value = {
    id: task.id,
    mode,
    originX: e.clientX,
    deltaDays: 0,
    raw: { start: rawOf(task, 'start'), end: rawOf(task, 'end') },
  }
  window.addEventListener('pointermove', onDragMove)
  window.addEventListener('pointerup', onDragEnd, { once: true })
}

function onDragMove(e: PointerEvent) {
  if (!drag.value) return
  drag.value.deltaDays = Math.round((e.clientX - drag.value.originX) / dayWidth.value)
}

async function onDragEnd() {
  window.removeEventListener('pointermove', onDragMove)
  const d = drag.value
  if (!d) return
  const dd = d.deltaDays
  drag.value = null
  if (!dd) return
  const task = tasks.value.find((x) => x.id === d.id)
  if (!task) return

  const patch: Record<string, string> = {}
  if (d.mode === 'move' || d.mode === 'resize-start') {
    const ns = task.start.add({ days: dd })
    patch[startField.value] = serialize(ns, d.raw.start, fieldType(startField.value))
  }
  if (d.mode === 'move' || d.mode === 'resize-end') {
    const ne = task.end.add({ days: dd })
    patch[endField.value] = serialize(ne, d.raw.end, fieldType(endField.value))
  }

  // optimistic
  if (d.mode === 'move') { task.start = task.start.add({ days: dd }); task.end = task.end.add({ days: dd }) }
  else if (d.mode === 'resize-start') task.start = task.start.add({ days: dd })
  else task.end = task.end.add({ days: dd })
  if (task.end.compare(task.start) < 0) task.end = task.start
  triggerRef(tasks)

  try {
    isSaving.value = true
    await docsApi.update(props.doctype.name, task.id, patch)
  } catch (e) {
    console.error('Gantt: reschedule failed', e)
    toast.error(t('Could not update dates'))
    await load()
  } finally {
    isSaving.value = false
  }
}

function rawOf(task: GanttTask, which: 'start' | 'end'): string {
  return `${task[which].toString()}T00:00:00`
}
function serialize(d: CalendarDate, original: unknown, ftype: string): string {
  const day = d.toString()
  if (ftype !== 'Datetime') return day
  const orig = String(original ?? '')
  const timePart = orig.includes('T') ? orig.split('T')[1] : orig.slice(11) || '00:00:00'
  return `${day}T${timePart || '00:00:00'}`
}

function openTask(task: GanttTask) {
  if (drag.value) return
  router.push(docUrl(props.doctype.name, task.id, props.workspace))
}

/**
 * The bar's text. When the title only repeats the row's label (a row per
 * document, or a row per employee whose name is the title) the bar shows its
 * dates and length instead - the colour and the legend already tell the status.
 */
function barLabel(task: GanttTask): string {
  const rowLabel = groupField.value ? task.groupLabel : task.title
  if (task.title !== rowLabel) return task.title
  const days = daysBetween(task.start, task.end) + 1
  return `${fmtShortSpan(task)} · ${t('{n} d', { n: days })}`
}

function fmtShortSpan(task: GanttTask) {
  const short = (d: CalendarDate) => formatCalendarDate(d, { day: '2-digit', month: '2-digit' })
  return task.start.compare(task.end) === 0 ? short(task.start) : `${short(task.start)}–${short(task.end)}`
}

function fmtSpan(task: GanttTask) {
  const short = (d: CalendarDate) => formatCalendarDate(d, { day: '2-digit', month: '2-digit', year: '2-digit' })
  return `${short(task.start)} → ${short(task.end)}`
}

const scaleOptions = computed<{ value: GanttScale; label: string }[]>(() => [
  { value: 'month', label: t('Month') },
  { value: 'quarter', label: t('Quarter') },
  { value: 'year', label: t('Year') },
])

// Print: the whole chart (no scrolling) in a window of its own, landscape
const chartEl = ref<HTMLElement | null>(null)
const legendEl = ref<HTMLElement | null>(null)
function printChart() {
  if (!chartEl.value) return
  const win = window.open('', '_blank')
  if (!win) return
  const doc = win.document
  doc.documentElement.className = document.documentElement.className
  doc.title = `${props.doctype.label} · ${periodLabel.value}`
  for (const node of document.querySelectorAll('link[rel="stylesheet"], style')) {
    doc.head.appendChild(doc.importNode(node, true))
  }
  const page = doc.createElement('style')
  page.textContent = `@page { size: landscape; margin: 10mm }
body { background: white; -webkit-print-color-adjust: exact; print-color-adjust: exact }
.sticky { position: static !important }
.gantt-print-title { font: 600 16px sans-serif; margin: 0 0 8px }`
  doc.head.appendChild(page)
  const heading = doc.createElement('h1')
  heading.className = 'gantt-print-title'
  heading.textContent = doc.title
  doc.body.append(heading)
  if (legendEl.value) doc.body.append(doc.importNode(legendEl.value, true))
  doc.body.append(doc.importNode(chartEl.value, true))
  // Give the copied stylesheets a moment to load before the print dialog.
  setTimeout(() => { win.focus(); win.print() }, 500)
}
</script>

<template>
  <div class="flex flex-col h-full bg-card border border-border/60 rounded-lg overflow-hidden">
    <!-- Toolbar -->
    <div class="flex flex-wrap items-center justify-between gap-3 p-3 border-b border-border/40 bg-muted/20">
      <div class="flex items-center gap-2">
        <div class="size-8 rounded-lg bg-primary/10 flex items-center justify-center border border-primary/20">
          <ChartGantt class="size-4 text-primary" />
        </div>
        <h2 class="text-base font-semibold text-foreground first-letter:uppercase">{{ periodLabel }}</h2>
        <span v-if="isSaving" class="text-primary animate-pulse">{{ t('Updating…') }}</span>
        <span v-if="truncated" class="text-muted-foreground">
          {{ t('Showing the first {n} of {total} records', { n: truncated.shown, total: truncated.total }) }}
        </span>
      </div>

      <div class="flex items-center gap-2">
        <Spinner v-if="isLoading" />
        <Select v-if="groupOptions.length" :model-value="groupField || NO_GROUP" @update:model-value="pickGroup">
          <SelectTrigger size="sm" class="w-44" :aria-label="t('Group by')">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem :value="NO_GROUP">{{ t('No grouping') }}</SelectItem>
            <SelectItem v-for="f in groupOptions" :key="f.fieldname" :value="f.fieldname">
              {{ t('Group by') }}: {{ f.label }}
            </SelectItem>
          </SelectContent>
        </Select>
        <ToggleGroup type="single" variant="outline" size="sm" :model-value="scale"
          @update:model-value="(v) => v && (scale = v as GanttScale)">
          <ToggleGroupItem v-for="opt in scaleOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</ToggleGroupItem>
        </ToggleGroup>
        <ButtonGroup>
          <Button variant="outline" size="icon-sm" :aria-label="t('Previous')" @click="shift(-1)"><ChevronLeft /></Button>
          <Button variant="outline" size="sm" @click="goToday">{{ t('Today') }}</Button>
          <Button variant="outline" size="icon-sm" :aria-label="t('Next')" @click="shift(1)"><ChevronRight /></Button>
        </ButtonGroup>
        <Button variant="outline" size="icon-sm" :aria-label="t('Print')" :title="t('Print')"
          :disabled="!isConfigured" @click="printChart">
          <Printer />
        </Button>
      </div>
    </div>

    <!-- Status colours -->
    <div v-if="legend.length && isConfigured" ref="legendEl" class="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-1.5 border-b border-border/40 text-muted-foreground">
      <span v-for="item in legend" :key="item.label" class="flex items-center gap-1.5">
        <span class="size-2.5 rounded-sm" :class="item.dotClass" />{{ item.label }}
      </span>
    </div>

    <!-- Not configured -->
    <div v-if="!isConfigured" class="flex-1 flex flex-col items-center justify-center gap-2 p-10 text-center text-muted-foreground">
      <ChartGantt class="size-8 opacity-40" />
      <p>{{ t('The Gantt chart needs start and end fields (Date/Datetime).') }}</p>
      <p>{{ t('Choose them in the Builder → «Views» tab → «Gantt chart».') }}</p>
    </div>

    <!-- Chart -->
    <div v-else ref="scrollEl" class="flex-1 min-h-0 overflow-auto custom-scrollbar relative">
      <div ref="chartEl" class="flex bg-card" :style="{ width: `${chartWidth + LEFT_COL_W}px` }">
        <!-- Frozen row column -->
        <div class="sticky left-0 z-30 shrink-0 border-r border-border/40 bg-card" :style="{ width: `${LEFT_COL_W}px` }">
          <div class="sticky top-0 z-40 border-b border-border/40 bg-card px-3 flex items-end pb-2 font-semibold text-muted-foreground uppercase tracking-wider"
            :style="{ height: `${HEADER_H}px` }">
            {{ props.doctype.label }}
          </div>
          <template v-for="row in rows" :key="row.key">
            <div v-if="groupField"
              class="flex items-center gap-2 px-3 border-b border-border/20"
              :style="{ height: `${row.laneCount * ROW_H}px` }">
              <span class="truncate text-sm text-foreground" :title="row.label">{{ row.label }}</span>
              <span class="ml-auto shrink-0 text-muted-foreground">{{ row.tasks.length }}</span>
            </div>
            <div v-else
              class="flex items-center gap-2 px-3 border-b border-border/20 cursor-pointer hover:bg-muted/40 transition-colors"
              :style="{ height: `${ROW_H}px` }" @click="openTask(row.tasks[0])">
              <span class="size-2 rounded-full shrink-0" :class="row.tasks[0].color.dotClass"
                :style="row.tasks[0].color.css ? { background: row.tasks[0].color.css } : undefined" />
              <span class="truncate text-sm text-foreground" :title="row.label">{{ row.label }}</span>
            </div>
          </template>
        </div>

        <!-- Timeline: clipped to the period (clip keeps the sticky header working) -->
        <div class="relative overflow-x-clip" :style="{ width: `${chartWidth}px` }">
          <!-- Header -->
          <div class="sticky top-0 z-20 bg-card/95 backdrop-blur border-b border-border/40"
            :style="{ height: `${HEADER_H}px` }">
            <div v-for="(tick, i) in ticks" :key="i"
              class="absolute top-0 h-full border-l border-border/40 flex flex-col justify-end pb-1.5 px-1.5 overflow-hidden"
              :style="{ transform: `translateX(${tick.x}px)`, width: `${tick.width}px` }">
              <span class="text-[11px] font-semibold text-foreground leading-none truncate">{{ tick.label }}</span>
              <span v-if="tick.sub" class="text-[10px] text-muted-foreground leading-none mt-0.5 truncate">{{ tick.sub }}</span>
            </div>
          </div>

          <!-- Body -->
          <div class="relative" :style="{ height: `${chartHeight}px` }">
            <!-- weekend bands -->
            <div v-for="(x, i) in weekendBands" :key="'wb' + i"
              class="absolute top-0 bottom-0 bg-muted/25 pointer-events-none"
              :style="{ transform: `translateX(${x}px)`, width: `${dayWidth}px` }" />
            <!-- grid lines -->
            <div v-for="(x, i) in gridLines" :key="'gl' + i"
              class="absolute top-0 bottom-0 border-l border-border/25 pointer-events-none"
              :style="{ transform: `translateX(${x}px)` }" />
            <!-- row separators -->
            <div v-for="row in rows" :key="'rs' + row.key"
              class="absolute left-0 right-0 border-b border-border/15 pointer-events-none"
              :style="{ top: `${(row.firstLane + row.laneCount) * ROW_H}px` }" />
            <!-- today -->
            <div v-if="showToday" class="absolute top-0 bottom-0 w-px bg-primary/70 z-10 pointer-events-none"
              :style="{ transform: `translateX(${todayX}px)` }">
              <span class="absolute -top-0 -translate-x-1/2 size-1.5 rounded-full bg-primary" />
            </div>

            <!-- dependency arrows -->
            <svg v-if="arrows.length" class="absolute inset-0 w-full h-full pointer-events-none z-[5]" :width="chartWidth" :height="chartHeight">
              <g fill="none" stroke="var(--muted-foreground)" stroke-width="1.5" opacity="0.55">
                <path v-for="(a, i) in arrows" :key="'a' + i" :d="a.d" />
                <path v-for="(a, i) in arrows" :key="'h' + i" :d="a.head" stroke-linejoin="round" />
              </g>
            </svg>

            <!-- bars -->
            <div v-for="{ task, lane } in bars" :key="task.id"
              class="absolute h-6 rounded-md shadow-sm ring-1 ring-black/5 flex items-center overflow-hidden group cursor-grab active:cursor-grabbing select-none"
              :class="task.color.className"
              :style="barStyle(task, lane)"
              :title="[task.title, task.status, fmtSpan(task)].filter(Boolean).join(' · ')"
              @pointerdown="onBarPointerDown($event, task, 'move')"
              @click="openTask(task)">
              <span v-if="task.progress > 0" class="absolute inset-y-0 left-0 bg-black/25"
                :style="{ width: `${task.progress}%` }" />
              <span class="relative px-2 text-[11px] font-medium truncate">
                {{ barLabel(task) }}<template v-if="task.progress > 0"> · {{ Math.round(task.progress) }}%</template>
              </span>
              <span class="absolute inset-y-0 left-0 w-1.5 cursor-ew-resize opacity-0 group-hover:opacity-100 bg-white/40"
                @pointerdown.stop="onBarPointerDown($event, task, 'resize-start')" />
              <span class="absolute inset-y-0 right-0 w-1.5 cursor-ew-resize opacity-0 group-hover:opacity-100 bg-white/40"
                @pointerdown.stop="onBarPointerDown($event, task, 'resize-end')" />
            </div>

            <div v-if="!isLoading && !tasks.length"
              class="absolute inset-0 flex items-center justify-center text-muted-foreground">
              {{ t('No documents in this period.') }}
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.custom-scrollbar::-webkit-scrollbar { width: 8px; height: 8px; }
.custom-scrollbar::-webkit-scrollbar-track { background: transparent; }
.custom-scrollbar::-webkit-scrollbar-thumb {
  background: var(--border);
  border-radius: 10px;
  border: 2px solid transparent;
  background-clip: padding-box;
}
.custom-scrollbar::-webkit-scrollbar-thumb:hover { background-color: var(--muted-foreground); }
</style>
