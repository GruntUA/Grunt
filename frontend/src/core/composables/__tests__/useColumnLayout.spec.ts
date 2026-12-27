import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ get: vi.fn(async () => ({})), save: vi.fn(async () => {}) }))
vi.mock('@/core/api/viewSettings', () => ({ ANY_DOCTYPE: '*', viewSettingsApi: api }))

import { pinnedOffsets, useColumnLayout } from '../useColumnLayout'

beforeEach(() => localStorage.clear())

describe('useColumnLayout', () => {
  it('pins the first column until told otherwise', () => {
    const layout = useColumnLayout('A')
    expect(layout.pinned.value).toBe(1)
    layout.togglePinned(3)
    expect(layout.pinned.value).toBe(3)
    layout.togglePinned(3)
    expect(layout.pinned.value).toBe(0)
  })

  it('keeps a width within bounds, for the next visit too', () => {
    const layout = useColumnLayout('B')
    layout.setWidth('title', 10)
    layout.setWidth('note', 200.4)
    expect(useColumnLayout('B').widths.value).toEqual({ title: 64, note: 200 })
  })

  it('is back to the defaults once nothing differs from them', () => {
    const layout = useColumnLayout('C')
    layout.setWidth('title', 100)
    expect(layout.isCustomized.value).toBe(true)
    layout.setWidth('title', null)
    expect(layout.isCustomized.value).toBe(false)
  })

  it('ignores a stored value of another shape', () => {
    localStorage.setItem('grunt_column_layout_v1_D', '{"widths":{"title":"wide"},"pinned":1}')
    expect(useColumnLayout('D').widths.value).toEqual({})
  })
})

describe('pinnedOffsets', () => {
  const widths = [48, 200, 150, 400]

  it('places each pinned column after the ones before it', () => {
    expect(pinnedOffsets(widths, 2, 797)).toEqual([0, 48, 248])
  })
  it('pins nothing in a table that fits', () => {
    expect(pinnedOffsets(widths, 2, 798)).toEqual([])
    expect(pinnedOffsets(widths, 0, 500)).toEqual([])
  })
  it('leaves only the first column when the pinned ones take over half of the view', () => {
    expect(pinnedOffsets(widths, 2, 700)).toEqual([0, 48])
  })
})
