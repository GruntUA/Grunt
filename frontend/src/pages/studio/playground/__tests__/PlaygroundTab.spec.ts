import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

const state = vi.hoisted(() => ({ report: null as unknown }))

vi.mock('@/core/api/client', () => {
  const post = vi.fn(async (_url: string, _body?: unknown) => ({ data: { data: state.report } }))
  return { default: { post, request: (cfg: { url: string; data?: unknown }) => post(cfg.url, cfg.data) } }
})

const TARGET = vi.hoisted(() => ({
  name: 'PlayItem',
  fields: [{ fieldname: 'code', label: 'Code', fieldtype: 'Data' }],
}))
const store = vi.hoisted(() => ({ get: vi.fn(async () => TARGET), invalidate: vi.fn() }))
vi.mock('@/stores/doctype', () => ({ useDocTypeStore: () => store }))

// The target's form: one input for "code"; the errors it is given are shown.
vi.mock('@/core/renderer/FormRenderer.vue', () => ({
  default: defineComponent({
    props: { modelValue: { type: Object, default: () => ({}) }, errors: { type: Object, default: () => ({}) } },
    emits: ['update:modelValue', 'update:activeTab'],
    setup(props, { emit }) {
      return () =>
        h('div', [
          h('input', {
            'data-test': 'code',
            onInput: (e: Event) => emit('update:modelValue', { ...props.modelValue, code: (e.target as HTMLInputElement).value }),
          }),
          h('span', { 'data-test': 'errors' }, JSON.stringify(props.errors)),
        ])
    },
  }),
}))
vi.mock('@/components/dashboard/sections/DocFiltersEditor.vue', () => ({
  default: defineComponent({ setup: () => () => h('div') }),
}))

import i18n from '@/plugins/i18n'
import api from '@/core/api/client'
import PlaygroundTab from '../PlaygroundTab.vue'

let w: VueWrapper | undefined
afterEach(() => {
  w?.unmount()
  vi.clearAllMocks()
  state.report = null
})

function mountIt(modelValue: Record<string, unknown>) {
  w = mount(PlaygroundTab, {
    props: { doctype: { name: 'DocType', fields: [] } as never, modelValue },
    global: { plugins: [i18n] },
  })
  return w
}

const button = (w: VueWrapper, text: string) => w.findAll('button').find((b) => b.text().includes(text))!
const SAVED = { name: 'PlayItem', created_at: '2026-12-05', modified_at: '2026-12-05' }

describe('DocType playground tab', () => {
  it('asks to save a new DocType first', async () => {
    const w = mountIt({ name: 'PlayItem' })
    await flushPromises()
    expect(w.text()).toContain('Save the DocType to try it out.')
    expect(w.find('[data-test="code"]').exists()).toBe(false)
  })

  it('tries the document and puts the refusal on its fields', async () => {
    state.report = {
      created: { error: { status: 422, code: null, message: 'code: Required', details: ['code: Required'], fields: { code: 'Required' } } },
      list: null,
      effects: [],
    }
    const w = mountIt(SAVED)
    await flushPromises()
    expect(store.invalidate).toHaveBeenCalledWith('PlayItem')

    await w.find('[data-test="code"]').setValue('x')
    await button(w, 'Try to create').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith('/api/v1/method/grunt.api.v1.meta.try_doctype', {
      doctype: 'PlayItem',
      doc: { code: 'x' },
      query: null,
    })
    expect(w.find('[data-test="errors"]').text()).toBe('{"code":"Required"}')
    expect(w.text()).toContain('The server refused the document')
    expect(w.text()).toContain('POST /api/v1/docs/PlayItem')
  })

  it('runs the list request with the trial document and shows what is skipped', async () => {
    state.report = {
      created: { doc: { name: 'p1', code: 'x' } },
      list: { result: { data: [{ name: 'p1' }], meta: { total: 1 } }, ignored: ['nope'] },
      effects: [{ kind: 'webhook', text: 'Webhook “w”: POST https://hooks.example.com' }],
    }
    const w = mountIt(SAVED)
    await flushPromises()

    await button(w, 'Run the request').trigger('click')
    await flushPromises()

    const [, body] = vi.mocked(api.post).mock.calls[0] as [string, Record<string, unknown>]
    expect(body.doc).toEqual({})
    expect(body.query).toMatchObject({ filters: null, fields: [], limit: 20 })
    expect(w.text()).toContain('nope')
    expect(w.text()).toContain('hooks.example.com')
    expect(w.text()).toContain('Created document')
    expect(w.text()).toContain('GET /api/v1/docs/PlayItem?per_page=20')
  })
})
