import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.hoisted(() => {
  // jsdom lacks matchMedia; something in the component's import chain reads it on load.
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
})
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const list = vi.fn()
const save = vi.fn()
vi.mock('@/core/api/savedFilters', () => ({
  savedFiltersApi: { list: (...a: unknown[]) => list(...a), save: (...a: unknown[]) => save(...a), remove: vi.fn() },
}))

import FilterBar from '../FilterBar.vue'
import { i18n } from '@/plugins/i18n'
import type { DocField } from '@/types'

const F = [{ fieldname: 'status', op: '=', value: 'Open' }]
let w: VueWrapper | undefined

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})
afterEach(() => { w?.unmount(); list.mockReset(); save.mockReset() })

describe('FilterBar saved filters', () => {
  it('sends local presets up once, then drops the local copy', async () => {
    localStorage.setItem('grunt_filter_presets_Task', JSON.stringify([
      { name: 'Old', filters: F },
      { name: 'Kept', filters: F },
    ]))
    list.mockResolvedValue([{ name: 'a', title: 'Kept', filters: F, shared_with: 'Nobody', roles: [], mine: true }])
    save.mockImplementation(async (_dt: string, title: string) => ({ name: 'b', title, filters: F, shared_with: 'Nobody', roles: [], mine: true }))
    w = mount(FilterBar, { props: { fields: [], doctype: 'Task' }, global: { plugins: [i18n] } })
    await flushPromises()
    expect(save).toHaveBeenCalledTimes(1)
    expect(save).toHaveBeenCalledWith('Task', 'Old', F)
    expect(localStorage.getItem('grunt_filter_presets_Task')).toBeNull()
  })

  it('offers a preset with groups only where groups work', async () => {
    const grouped = [{ match: 'any', items: [F[0], { ...F[0], value: 'New' }] }]
    list.mockResolvedValue([
      { name: 'a', title: 'Flat', filters: F, shared_with: 'Nobody', roles: [], mine: true },
      { name: 'b', title: 'Grouped', filters: grouped, shared_with: 'Nobody', roles: [], mine: true },
    ])
    const fields = [{ fieldname: 'status', label: 'Status', fieldtype: 'Data', in_filter: true }] as DocField[]
    for (const groups of [false, true]) {
      w = mount(FilterBar, { props: { fields, doctype: 'Task', groups }, global: { plugins: [i18n] }, attachTo: document.body })
      await flushPromises()
      await w.get('button').trigger('click')
      await flushPromises()
      expect(document.body.textContent).toContain('Flat')
      expect(document.body.textContent!.includes('Grouped')).toBe(groups)
      expect(document.body.textContent!.includes('Add a Group')).toBe(groups)
      if (groups) {
        const click = (text: string) => {
          [...document.querySelectorAll<HTMLElement>('[data-slot="badge"], button')].find((b) => b.textContent?.trim() === text)!.click()
        }
        click('Grouped')
        await flushPromises()
        click('Apply Filters')
        expect(w.emitted('change')).toMatchObject([[grouped]])
      }
      w.unmount()
      w = undefined
    }
  })
})
