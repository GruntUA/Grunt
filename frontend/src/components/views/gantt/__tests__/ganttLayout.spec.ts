import { describe, it, expect } from 'vitest'
import { CalendarDate, parseDate } from '@internationalized/date'
import { buildRows, overlapFilters, packLanes, periodOf, shiftPeriod } from '../ganttLayout'

const d = (iso: string) => parseDate(iso)
const span = (start: string, end: string) => ({ start: d(start), end: d(end) })
const str = (p: { start: CalendarDate; end: CalendarDate }) => `${p.start}..${p.end}`

describe('periodOf', () => {
  it('a month, a quarter and a year around a date', () => {
    expect(str(periodOf(d('2026-02-14'), 'month'))).toBe('2026-02-01..2026-02-28')
    expect(str(periodOf(d('2026-05-31'), 'quarter'))).toBe('2026-04-01..2026-06-30')
    expect(str(periodOf(d('2026-12-05'), 'quarter'))).toBe('2026-10-01..2026-12-31')
    expect(str(periodOf(d('2026-07-01'), 'year'))).toBe('2026-01-01..2026-12-31')
  })

  it('shifts by whole periods across years', () => {
    const q4 = periodOf(d('2026-11-01'), 'quarter')
    expect(str(shiftPeriod(q4, 'quarter', 1))).toBe('2027-01-01..2027-03-31')
    expect(str(shiftPeriod(periodOf(d('2026-01-31'), 'month'), 'month', -1))).toBe('2025-12-01..2025-12-31')
  })
})

describe('overlapFilters', () => {
  it('a span overlaps when it starts before the end and ends after the start', () => {
    expect(overlapFilters('from_date', 'to_date', periodOf(d('2026-03-10'), 'month'))).toEqual({
      from_date__lte: '2026-03-31',
      to_date__gte: '2026-03-01',
    })
  })
})

describe('packLanes', () => {
  it('overlapping spans get their own lane, later ones reuse a free lane', () => {
    const { lanes, count } = packLanes([
      span('2026-01-01', '2026-01-10'),
      span('2026-01-05', '2026-01-08'),
      span('2026-01-09', '2026-01-12'),
      span('2026-01-11', '2026-01-15'),
    ])
    expect(lanes).toEqual([0, 1, 1, 0])
    expect(count).toBe(2)
  })

  it('a span starting the day another ends overlaps it', () => {
    expect(packLanes([span('2026-01-01', '2026-01-05'), span('2026-01-05', '2026-01-06')]).lanes).toEqual([0, 1])
  })

  it('no spans still take one lane', () => {
    expect(packLanes([]).count).toBe(1)
  })
})

describe('buildRows', () => {
  const task = (title: string, start: string, end: string, group = '', groupLabel = 'No value') =>
    ({ title, start: d(start), end: d(end), group, groupLabel })

  it('without grouping every task is a row, in start order', () => {
    const rows = buildRows([task('B', '2026-02-01', '2026-02-02'), task('A', '2026-01-01', '2026-01-02')], false)
    expect(rows.map((r) => r.label)).toEqual(['A', 'B'])
    expect(rows.map((r) => r.firstLane)).toEqual([0, 1])
  })

  it('grouped: one row per value by label, unset last, lanes counted across rows', () => {
    const rows = buildRows([
      task('Leave 1', '2026-01-01', '2026-01-10', 'emp-2', 'Шевченко'),
      task('Leave 2', '2026-01-05', '2026-01-07', 'emp-2', 'Шевченко'),
      task('Leave 3', '2026-01-03', '2026-01-04', ''),
      task('Leave 4', '2026-02-01', '2026-02-03', 'emp-1', 'Коваленко'),
    ], true)
    expect(rows.map((r) => [r.label, r.tasks.length, r.laneCount, r.firstLane])).toEqual([
      ['Коваленко', 1, 1, 0],
      ['Шевченко', 2, 2, 1],
      ['No value', 1, 1, 3],
    ])
  })
})
