import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { DocField } from '@/types'
import i18n from '@/plugins/i18n'

vi.hoisted(() => {
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
  })) as never
  Element.prototype.setPointerCapture = () => {} // jsdom knows no active pointer
})
vi.mock('@/core/api/viewSettings', () => ({
  ANY_DOCTYPE: '*',
  viewSettingsApi: { get: async () => ({}), save: async () => {} },
}))
vi.mock('@/core/composables/useListBadges', () => ({
  useListBadges: () => ({ badges: { value: {} }, toggleLike: () => {} }),
}))

import GruntDataTable from '../GruntDataTable.vue'
import { COLUMN_LAYOUT, useColumnLayout, type ColumnLayout } from '@/core/composables/useColumnLayout'

const fields = [
  { fieldname: 'title', fieldtype: 'Data', label: 'Title' },
  { fieldname: 'note', fieldtype: 'Data', label: 'Note' },
] as DocField[]

let w: VueWrapper
let layout: ColumnLayout
beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  layout = useColumnLayout('Task')
  w = mount(GruntDataTable, {
    props: {
      columns: fields.map((f) => ({ key: f.fieldname, label: f.label, sortable: true })),
      rows: [{ id: '1', title: 'One', note: 'First' }],
      fields, isLoading: false, sortKey: '', sortOrder: 'asc', selectedIds: [],
    },
    global: { plugins: [i18n], provide: { [COLUMN_LAYOUT as symbol]: layout } },
  })
})
afterEach(() => w.unmount())

const heading = (key: string) => w.find(`th[data-column="${key}"]`)

function pointer(el: Element, type: string, clientX: number) {
  el.dispatchEvent(new MouseEvent(type, { clientX, button: 0, bubbles: true, cancelable: true }))
}

describe('GruntDataTable column width', () => {
  it('follows a drag of the heading edge, without sorting', async () => {
    const th = heading('note')
    Object.defineProperty(th.element, 'offsetWidth', { value: 150 })
    const edge = th.find('[data-slot="column-resizer"]').element
    pointer(edge, 'pointerdown', 300)
    pointer(edge, 'pointermove', 350)
    pointer(edge, 'pointerup', 350)
    pointer(edge, 'click', 350)
    pointer(edge, 'pointermove', 500)
    await w.vm.$nextTick()
    expect(layout.widths.value).toEqual({ note: 200 })
    expect(heading('note').attributes('style')).toContain('width: 200px')
    expect(w.findAll('tbody td')[2].attributes('style')).toContain('max-width: 200px')
    expect(w.emitted('sort')).toBeUndefined()
  })

  it('returns to the automatic width on a double click', async () => {
    layout.setWidth('note', 200)
    await w.vm.$nextTick()
    await heading('note').find('[data-slot="column-resizer"]').trigger('dblclick')
    expect(layout.widths.value).toEqual({})
  })
})
