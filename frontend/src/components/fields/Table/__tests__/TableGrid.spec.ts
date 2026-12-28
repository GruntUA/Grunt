import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'
import type { DocField } from '@/types'
import i18n from '@/plugins/i18n'

vi.hoisted(() => {
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
  })) as any
  Element.prototype.scrollIntoView ??= () => {}
  Element.prototype.hasPointerCapture ??= () => false
})

const child = vi.hoisted(() => ({
  name: 'OrderItem',
  fields: [
    { fieldname: 'item', fieldtype: 'Data', label: 'Item', in_list_view: true },
    { fieldname: 'qty', fieldtype: 'Int', label: 'Qty', in_list_view: true },
    { fieldname: 'note', fieldtype: 'Data', label: 'Note' },
    { fieldname: 'body', fieldtype: 'RichText', label: 'Body' },
  ],
}))
const api = vi.hoisted(() => ({ ANY_DOCTYPE: '*', viewSettingsApi: { get: vi.fn(), save: vi.fn() } }))

vi.mock('@/core/api/viewSettings', () => api)
vi.mock('@/stores/doctype', () => ({ useDocTypeStore: () => ({ get: async () => child }) }))
vi.mock('@/components/views/list/useCardLayout', () => ({ useCardLayout: () => ref(false) }))

import Table from '../Table.vue'
import { clearViewSettingsCache } from '@/core/composables/useViewSetting'

globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as any

const field = { fieldname: 'items', fieldtype: 'Table', label: 'Items', options: 'OrderItem' } as DocField
const rows = [
  { name: 'r1', item: 'Nut', qty: 10 },
  { name: 'r2', item: 'Bolt', qty: 9 },
  { name: 'r3', item: 'Nut', qty: 1 },
]

let w: VueWrapper
async function open(props = {}) {
  // Read-only: cells are plain text.
  w = mount(Table, {
    props: { field, modelValue: rows, disabled: true, doc: { name: 'O-1' }, ...props },
    attachTo: document.body,
    global: { plugins: [i18n] },
  })
  await flushPromises()
}
const quantities = () => w.findAll('tbody tr').map((tr) => tr.findAll('td')[2].text())
const headings = () => w.findAll('th').map((th) => th.text()).filter(Boolean)
const inBody = (selector: string, text: string) =>
  [...document.body.querySelectorAll<HTMLElement>(selector)].find((e) => e.textContent?.includes(text))!

beforeEach(() => {
  localStorage.clear()
  clearViewSettingsCache()
  api.viewSettingsApi.get.mockResolvedValue({})
  api.viewSettingsApi.save.mockResolvedValue(undefined)
})
afterEach(() => { w.unmount(); document.body.innerHTML = '' })

async function openMenu(label: string) {
  await w.findAll('th button').find((b) => b.text().includes(label))!.trigger('click')
  await flushPromises()
}

describe('Table field grid', () => {
  it('sorts by a column from its heading', async () => {
    await open()
    await openMenu('Qty')
    inBody('[data-slot="popover-content"] button', 'Ascending').click()
    await flushPromises()
    expect(quantities()).toEqual(['1', '9', '10'])
    expect(w.findAll('th').find((th) => th.text().includes('Qty'))!.attributes('aria-sort')).toBe('ascending')
    expect(w.emitted('update:modelValue')).toBeUndefined()
  })

  it('filters by the values of a column, and forgets it on another document', async () => {
    await open()
    await openMenu('Item')
    const option = inBody('[data-slot="command-item"]', 'Nut')
    expect(option.textContent).toContain('2')
    option.click()
    await flushPromises()
    expect(quantities()).toEqual(['10', '1'])
    await w.setProps({ doc: { name: 'O-2' } })
    expect(quantities()).toHaveLength(3)
  })

  it('shows the columns the user picked, plain fields only', async () => {
    api.viewSettingsApi.get.mockResolvedValue({ grid: ['qty', 'note', 'body', 'gone'] })
    await open()
    expect(headings()).toEqual(['#', 'Qty', 'Note'])
  })
})
