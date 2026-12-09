import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const { mockCall, toast, serverError } = vi.hoisted(() => ({
  mockCall: vi.fn(),
  toast: { warning: vi.fn(), error: vi.fn(), info: vi.fn(), success: vi.fn() },
  serverError: { show: vi.fn() },
}))

vi.mock('@/core/api/call', () => ({ call: mockCall }))
vi.mock('@/core/composables/useToast', () => ({ toast, useToast: () => toast }))
vi.mock('@/core/composables/useServerError', () => ({ useServerError: () => serverError }))

import { useMaintenanceStore, handleMaintenanceError } from '@/stores/maintenance'

const NOW = new Date('2026-12-09T12:00:00Z')

function announcement(name: string, extra: Record<string, unknown> = {}) {
  return {
    name,
    message: `msg ${name}`,
    level: 'Info',
    dismissible: true,
    show_from: null,
    show_until: null,
    modified: '2026-12-09T10:00:00+00:00',
    ...extra,
  }
}

function status(announcements: unknown[], extra: Record<string, unknown> = {}) {
  return { active: false, message: '', enabled_at: null, source: null, announcements, ...extra }
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  vi.useFakeTimers()
  vi.setSystemTime(NOW)
  mockCall.mockReset()
  toast.warning.mockReset()
  serverError.show.mockReset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('maintenance store', () => {
  it('visibleAnnouncements respects window and dismiss', async () => {
    mockCall.mockResolvedValue(
      status([
        announcement('now'),
        announcement('later', { show_from: '2026-12-09T12:01:00+00:00' }),
        announcement('gone', { show_until: '2026-12-09T11:59:00+00:00' }),
      ]),
    )
    const store = useMaintenanceStore()
    await store.refresh()

    expect(store.visibleAnnouncements.map((a) => a.name)).toEqual(['now'])

    // The clock moves on: "later" appears without a reload.
    vi.advanceTimersByTime(60_000)
    expect(store.visibleAnnouncements.map((a) => a.name)).toEqual(['now', 'later'])

    store.dismiss(store.visibleAnnouncements[0])
    expect(store.visibleAnnouncements.map((a) => a.name)).toEqual(['later'])
  })

  it('dismiss reappears after modified changes', async () => {
    mockCall.mockResolvedValue(status([announcement('a')]))
    const store = useMaintenanceStore()
    await store.refresh()
    store.dismiss(store.visibleAnnouncements[0])
    expect(store.visibleAnnouncements).toEqual([])

    // Kept across reloads (another store instance reads localStorage).
    setActivePinia(createPinia())
    const again = useMaintenanceStore()
    await again.refresh()
    expect(again.visibleAnnouncements).toEqual([])

    mockCall.mockResolvedValue(status([announcement('a', { modified: '2026-12-09T11:00:00+00:00' })]))
    await again.refresh()
    expect(again.visibleAnnouncements.map((a) => a.name)).toEqual(['a'])
  })

  it('a non-dismissible announcement cannot be closed', async () => {
    mockCall.mockResolvedValue(status([announcement('c', { dismissible: false })]))
    const store = useMaintenanceStore()
    await store.refresh()
    store.dismiss(store.visibleAnnouncements[0])
    expect(store.visibleAnnouncements.map((a) => a.name)).toEqual(['c'])
  })

  it('refresh reads the maintenance state', async () => {
    mockCall.mockResolvedValue(status([], { active: true, message: 'Оновлення' }))
    const store = useMaintenanceStore()
    await store.refresh()
    expect(mockCall).toHaveBeenCalledWith('grunt.site.maintenance_api.get_status')
    expect(store.active).toBe(true)
    expect(store.message).toBe('Оновлення')
  })

  it('an older status answer that arrives last is ignored', async () => {
    let resolveOld!: (v: unknown) => void
    mockCall
      .mockReturnValueOnce(new Promise((r) => { resolveOld = r }))
      .mockResolvedValueOnce(status([], { active: true, message: 'new' }))
    const store = useMaintenanceStore()
    const older = store.refresh()
    await store.refresh()
    resolveOld(status([]))
    await older

    expect(store.active).toBe(true)
    expect(store.message).toBe('new')
  })

  it('a refusal (503) during a pending refresh is not undone by its answer', async () => {
    let resolveOld!: (v: unknown) => void
    mockCall.mockReturnValueOnce(new Promise((r) => { resolveOld = r }))
    const store = useMaintenanceStore()
    const pending = store.refresh()
    store.markActive('')
    resolveOld(status([]))
    await pending

    expect(store.active).toBe(true)
  })

  it('503 MAINTENANCE marks active and does not open ServerErrorModal', () => {
    const store = useMaintenanceStore()
    const error = {
      response: { status: 503, data: { success: false, error: { code: 'MAINTENANCE', message: 'Роботи' } } },
    }

    expect(handleMaintenanceError(error)).toBe(true)
    expect(store.active).toBe(true)
    expect(toast.warning).toHaveBeenCalledOnce()
    expect(serverError.show).not.toHaveBeenCalled()

    // Repeated refusals while the mode is known don't pile up toasts.
    handleMaintenanceError(error)
    expect(toast.warning).toHaveBeenCalledOnce()
  })

  it('other errors are left to the generic handling', () => {
    useMaintenanceStore()
    expect(handleMaintenanceError({ response: { status: 503, data: {} } })).toBe(false)
    expect(handleMaintenanceError({ response: { status: 500, data: { error: { code: 'MAINTENANCE' } } } })).toBe(false)
    expect(handleMaintenanceError(new Error('x'))).toBe(false)
  })
})
