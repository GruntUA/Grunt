import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

const state = vi.hoisted(() => ({ result: null as unknown }))

vi.mock('@/core/api/client', () => {
  const get = vi.fn(async (_url: string) => ({ data: { data: state.result } }))
  return { default: { get, request: (cfg: { url: string }) => get(cfg.url) } }
})

vi.mock('vue-router', () => ({
  RouterLink: defineComponent({
    props: { to: { type: String, default: '' } },
    setup(props, { slots }) {
      return () => h('a', { href: props.to }, slots.default?.())
    },
  }),
}))

import i18n from '@/plugins/i18n'
import DocConnections from '../DocConnections.vue'
import type { DocType } from '@/types'

const DT = { name: 'Counterparty', label: 'Counterparty', fields: [] } as unknown as DocType

// Contacts of the counterparty: rows of Contact.links (LinkedDocument).
const VIA_CHILD = {
  link_doctype: 'Contact',
  label: 'Contact',
  fieldname: 'link_name',
  via_child: true,
  count: 7,
  preview: [{ name: 'c1', title: 'Іван' }],
  names: ['c1', 'c2'],
  preset: { links: [{ link_name: 'cp1', link_doctype: 'Counterparty' }] },
}

let w: VueWrapper | undefined
afterEach(() => {
  w?.unmount()
  vi.clearAllMocks()
})

function mountIt(link: Record<string, unknown>) {
  state.result = { groups: [{ name: '', links: [link] }] }
  w = mount(DocConnections, {
    props: { dt: DT, document: { name: 'cp1' }, workspace: 'crm' },
    global: { plugins: [i18n] },
  })
  return w
}

describe('DocConnections via a child table', () => {
  it('"+" creates a record holding the link row', async () => {
    const w = mountIt(VIA_CHILD)
    await flushPromises()
    await w.find('button[aria-label^="New"]').trigger('click')
    expect(w.emitted('create-new')?.[0]).toEqual(['Contact', VIA_CHILD.preset, ''])
  })

  it('without a preset there is no "+"', async () => {
    const w = mountIt({ ...VIA_CHILD, preset: undefined })
    await flushPromises()
    expect(w.find('button[aria-label^="New"]').exists()).toBe(false)
  })

  it('"view all" filters the list by the parents\' names', async () => {
    const w = mountIt(VIA_CHILD)
    await flushPromises()
    await w.find('[data-slot="collapsible-trigger"]').trigger('click')
    await flushPromises()
    const href = w.findAll('a').map((a) => a.attributes('href')).find((h) => h?.includes('filter'))
    expect(decodeURIComponent(href ?? '')).toContain('filter[name__in]=c1,c2')
  })

  it('a direct link presets its Link field', async () => {
    const w = mountIt({ ...VIA_CHILD, via_child: false, fieldname: 'counterparty', preset: undefined })
    await flushPromises()
    await w.find('button[aria-label^="New"]').trigger('click')
    expect(w.emitted('create-new')?.[0]).toEqual(['Contact', { counterparty: 'cp1' }, ''])
  })
})

describe('DocConnections reloads', () => {
  it('a late reply about the previous document is dropped', async () => {
    const client = (await import('@/core/api/client')).default
    const get = vi.mocked(client.get)
    let releaseOld: (v: unknown) => void = () => {}
    get.mockImplementationOnce(() => new Promise((r) => (releaseOld = r)) as never)
    const w = mountIt(VIA_CHILD)
    state.result = { groups: [{ name: '', links: [{ ...VIA_CHILD, count: 1 }] }] }
    await w.setProps({ document: { name: 'cp2' } })
    await flushPromises()
    releaseOld({ data: { data: { groups: [{ name: '', links: [VIA_CHILD] }] } } })
    await flushPromises()
    expect(w.text()).toContain('1')
    expect(w.text()).not.toContain('7')
  })

  it('the previous document\'s "+ New" is gone while the next one loads', async () => {
    const client = (await import('@/core/api/client')).default
    const w = mountIt(VIA_CHILD)
    await flushPromises()
    vi.mocked(client.get).mockImplementationOnce(() => new Promise(() => {}) as never)
    await w.setProps({ document: { name: 'cp2' } })
    expect(w.find('button[aria-label^="New"]').exists()).toBe(false)
  })
})
