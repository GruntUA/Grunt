import { describe, it, expect, afterEach, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import type { DashboardWidget, DocType, ShortcutItem } from '@/types'

vi.hoisted(() => {
  // jsdom lacks matchMedia; the color mode in the import chain reads it on load.
  window.matchMedia ??= ((query: string) => ({
    matches: false, media: query, onchange: null,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
})

const ORDER: DocType = {
  name: 'Order',
  label: 'Order',
  fields: [
    { fieldname: 'title', label: 'Title', fieldtype: 'Data' },
    { fieldname: 'status', label: 'Status', fieldtype: 'Select', options: 'Open\nClosed' },
  ],
} as unknown as DocType

vi.mock('@/stores/doctype', () => ({
  useDocTypeStore: () => ({
    doctypes: [{ name: 'Order' }, { name: 'Invoice' }],
    get: async (name: string) => (name === 'Order' ? ORDER : { ...ORDER, name }),
  }),
}))

import TilesSection from '../TilesSection.vue'
import TileDocTypeOptions from '../TileDocTypeOptions.vue'
import DocFiltersEditor from '../DocFiltersEditor.vue'
import DocTypeCombobox from '@/components/DocTypeCombobox.vue'
import { WIDGET_FIELD_KEY, WIDGET_UPDATE_KEY } from '@/core/composables/useWidgetPropertyEditor'
import { getAvailableViewTypes } from '@/core/viewRegistry'
import { i18n } from '@/plugins/i18n'

let w: VueWrapper | undefined
afterEach(() => w?.unmount())

const passthrough = (tag: string) =>
  defineComponent({ inheritAttrs: false, setup: (_, { slots, attrs }) => () => h(tag, attrs, slots.default?.()) })

const stubs = {
  Select: passthrough('div'),
  SelectTrigger: passthrough('div'),
  SelectValue: passthrough('span'),
  SelectContent: passthrough('div'),
  SelectItem: defineComponent({
    props: { value: String },
    setup: (props, { slots }) => () => h('option', { value: props.value }, slots.default?.()),
  }),
  FilterBar: true,
  IconPicker: true,
}

function mountTiles(tiles: ShortcutItem[]) {
  const widget = ref({ id: 'w1', widget_type: 'shortcuts_grid', content: JSON.stringify(tiles) } as DashboardWidget)
  const update = vi.fn((key: string, val: unknown) => {
    widget.value = { ...widget.value, [key]: val }
  })
  w = mount(TilesSection, {
    global: {
      plugins: [i18n],
      provide: { [WIDGET_FIELD_KEY as symbol]: widget, [WIDGET_UPDATE_KEY as symbol]: update },
      stubs,
    },
  })
  const saved = () => JSON.parse(widget.value.content ?? '[]') as ShortcutItem[]
  return { wrap: w, saved }
}

const TILE: ShortcutItem = {
  title: 'Open orders',
  link_type: 'DocType',
  link_to: 'Order',
  filters: { status: 'Open' },
  view: 'kanban',
}

describe('TilesSection', () => {
  it('offers only the views available for the tile DocType', async () => {
    const { wrap } = mountTiles([TILE])
    await flushPromises()
    const offered = wrap.findComponent(TileDocTypeOptions).findAll('option').map(o => o.attributes('value'))
    expect(offered).toEqual(['__default', ...getAvailableViewTypes(ORDER)])
    expect(offered).not.toContain('tree')
  })

  it('stores the filters edited for a tile', async () => {
    const { wrap, saved } = mountTiles([{ ...TILE, filters: undefined }])
    await flushPromises()
    wrap.findComponent(DocFiltersEditor).vm.$emit('update:modelValue', { status: 'Closed' })
    expect(saved()[0].filters).toEqual({ status: 'Closed' })
    wrap.findComponent(DocFiltersEditor).vm.$emit('update:modelValue', null)
    expect(saved()[0]).not.toHaveProperty('filters')
  })

  it('the default view stores nothing', async () => {
    const { wrap, saved } = mountTiles([TILE])
    await flushPromises()
    wrap.findComponent(TileDocTypeOptions).vm.$emit('update:view', undefined)
    expect(saved()[0]).not.toHaveProperty('view')
  })

  it('another DocType drops the filters and view of the previous one', async () => {
    const { wrap, saved } = mountTiles([TILE])
    await flushPromises()
    wrap.findComponent(DocTypeCombobox).vm.$emit('update:modelValue', 'Invoice')
    expect(saved()[0]).toEqual({ title: 'Open orders', link_type: 'DocType', link_to: 'Invoice' })
  })

  it('another link type drops them too', async () => {
    const { wrap, saved } = mountTiles([TILE])
    await flushPromises()
    const urlButton = wrap.findAll('button').find(b => b.text() === 'URL')!
    await urlButton.trigger('click')
    expect(saved()[0].link_type).toBe('URL')
    expect(saved()[0]).not.toHaveProperty('filters')
    expect(saved()[0]).not.toHaveProperty('view')
  })
})
