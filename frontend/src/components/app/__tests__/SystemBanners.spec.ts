import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { setActivePinia, createPinia } from 'pinia'

const { mockCall, handlers } = vi.hoisted(() => ({
  mockCall: vi.fn(),
  handlers: new Map<string, (data: Record<string, unknown>) => void>(),
}))

vi.mock('@/core/api/call', () => ({ call: mockCall }))
vi.mock('@/core/composables/useNotifications', async () => {
  const { ref } = await import('vue')
  return {
    useNotifications: () => ({
      onUserEvent: (event: string, handler: (data: Record<string, unknown>) => void) => handlers.set(event, handler),
      offUserEvent: (event: string) => handlers.delete(event),
      wsConnected: ref(true),
    }),
  }
})

import i18n from '@/plugins/i18n'
import SystemBanners from '../SystemBanners.vue'

const mountBanners = () => mount(SystemBanners, { global: { plugins: [i18n] } })

function status(extra: Record<string, unknown> = {}) {
  return { active: false, message: '', enabled_at: null, source: null, announcements: [], ...extra }
}

let w: VueWrapper | undefined
beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  mockCall.mockReset()
  handlers.clear()
})
afterEach(() => w?.unmount())

describe('SystemBanners', () => {
  it('banner renders maintenance message non-dismissible', async () => {
    mockCall.mockResolvedValue(status({ active: true, message: 'Оновлення системи' }))
    w = mountBanners()
    await flushPromises()

    const banner = w.get('[data-testid="maintenance-banner"]')
    expect(banner.text()).toContain('Оновлення системи')
    expect(banner.find('button').exists()).toBe(false)
  })

  it('shows announcements and closes a dismissible one', async () => {
    mockCall.mockResolvedValue(
      status({
        announcements: [
          { name: 'a1', message: 'Роботи о 18:00', level: 'Warning', dismissible: true,
            show_from: null, show_until: null, modified: '2026-12-09T10:00:00+00:00' },
        ],
      }),
    )
    w = mountBanners()
    await flushPromises()

    expect(w.text()).toContain('Роботи о 18:00')
    await w.get('[data-testid="announcement-a1"] button').trigger('click')
    expect(w.text()).not.toContain('Роботи о 18:00')
  })

  it('reads the status again on the realtime events', async () => {
    mockCall.mockResolvedValue(status())
    w = mountBanners()
    await flushPromises()
    expect(w.find('[data-testid="maintenance-banner"]').exists()).toBe(false)

    mockCall.mockResolvedValue(status({ active: true }))
    handlers.get('maintenance')!({})
    await flushPromises()
    expect(w.find('[data-testid="maintenance-banner"]').exists()).toBe(true)
    expect(handlers.has('system_announcements')).toBe(true)
  })
})
