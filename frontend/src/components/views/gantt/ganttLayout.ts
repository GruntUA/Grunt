/**
 * Gantt layout - the visible period and the rows of bars, without Vue.
 *
 * The chart shows one period (a month, a quarter or a year) and loads only the
 * documents overlapping it. Without a group field every document is a row; with
 * one (`gantt_group_field`, e.g. the employee of a leave) a row holds every bar
 * of one value, stacked into lanes where they overlap.
 */
import { startOfMonth, type CalendarDate } from '@internationalized/date'

export type GanttScale = 'month' | 'quarter' | 'year'

const MONTHS: Record<GanttScale, number> = { month: 1, quarter: 3, year: 12 }

export interface GanttPeriod {
  start: CalendarDate
  /** Inclusive. */
  end: CalendarDate
}

/** The period of *scale* that holds *date*. */
export function periodOf(date: CalendarDate, scale: GanttScale): GanttPeriod {
  const start =
    scale === 'month' ? startOfMonth(date)
    : scale === 'quarter' ? date.set({ month: Math.floor((date.month - 1) / 3) * 3 + 1, day: 1 })
    : date.set({ month: 1, day: 1 })
  return { start, end: start.add({ months: MONTHS[scale] }).subtract({ days: 1 }) }
}

/** The period *steps* periods away (negative - earlier). */
export function shiftPeriod(period: GanttPeriod, scale: GanttScale, steps: number): GanttPeriod {
  return periodOf(period.start.add({ months: MONTHS[scale] * steps }), scale)
}

/** Raw list filters for the documents whose span overlaps *period*. */
export function overlapFilters(startField: string, endField: string, period: GanttPeriod): Record<string, string> {
  return {
    [`${startField}__lte`]: period.end.toString(),
    [`${endField}__gte`]: period.start.toString(),
  }
}

export interface Span {
  start: CalendarDate
  end: CalendarDate
}

/**
 * Lane of each span (sorted by start) so overlapping spans don't share one:
 * the first lane whose last span ended before this one starts.
 */
export function packLanes(spans: Span[]): { lanes: number[]; count: number } {
  const laneEnds: CalendarDate[] = []
  const lanes = spans.map((span) => {
    let lane = laneEnds.findIndex((end) => end.compare(span.start) < 0)
    if (lane < 0) lane = laneEnds.length
    laneEnds[lane] = span.end
    return lane
  })
  return { lanes, count: Math.max(laneEnds.length, 1) }
}

export interface Groupable extends Span {
  title: string
  /** The group value; `''` when not set. */
  group: string
  groupLabel: string
}

export interface GanttRow<T extends Groupable> {
  key: string
  label: string
  tasks: T[]
  /** Lane of each of `tasks`. */
  lanes: number[]
  laneCount: number
  /** Index of the row's first lane among all lanes. */
  firstLane: number
}

/**
 * Rows of the chart: one per task, or - *grouped* - one per group value, its
 * tasks in lanes. Groups are sorted by label, the unset group last.
 */
export function buildRows<T extends Groupable>(tasks: T[], grouped: boolean): GanttRow<T>[] {
  const sorted = [...tasks].sort((a, b) => a.start.compare(b.start) || a.title.localeCompare(b.title))
  const rows: GanttRow<T>[] = []
  let firstLane = 0
  const push = (key: string, label: string, members: T[]) => {
    const { lanes, count } = packLanes(members)
    rows.push({ key, label, tasks: members, lanes, laneCount: count, firstLane })
    firstLane += count
  }
  if (!grouped) {
    for (const task of sorted) push(`t:${rows.length}`, task.title, [task])
    return rows
  }
  const groups = new Map<string, T[]>()
  for (const task of sorted) {
    const members = groups.get(task.group)
    if (members) members.push(task)
    else groups.set(task.group, [task])
  }
  const keys = [...groups.keys()].sort((a, b) => {
    if (!a || !b) return a ? -1 : b ? 1 : 0
    return groups.get(a)![0].groupLabel.localeCompare(groups.get(b)![0].groupLabel)
  })
  for (const key of keys) {
    const members = groups.get(key)!
    push(`g:${key}`, members[0].groupLabel, members)
  }
  return rows
}
