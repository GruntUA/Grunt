import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

const state = vi.hoisted(() => ({ report: null as unknown, error: null as unknown }))

vi.mock('@/core/api/client', () => {
  const post = vi.fn(async (_url: string, _body?: unknown) => {
    if (state.error) throw state.error
    return { data: { data: state.report } }
  })
  return { default: { post, request: (cfg: { url: string; data?: unknown }) => post(cfg.url, cfg.data) } }
})

// The document picker: a plain input instead of the Link field (no API behind it).
vi.mock('@/core/fieldRegistry', () => ({
  getAsyncFieldComponent: () =>
    defineComponent({
      props: { modelValue: { type: String, default: null } },
      emits: ['update:modelValue'],
      setup(props, { emit }) {
        return () =>
          h('input', {
            'data-test': 'doc',
            value: props.modelValue ?? '',
            onInput: (e: Event) => emit('update:modelValue', (e.target as HTMLInputElement).value),
          })
      },
    }),
}))

import i18n from '@/plugins/i18n'
import api from '@/core/api/client'
import AutomationTrial from '../AutomationTrial.vue'

const REPORT = {
  automation: 'a1',
  doctype: 'ToDo',
  doc_name: 't1',
  run_as: 'admin@example.com',
  condition: { holds: false, error: null },
  status: 'Success',
  error: null,
  steps: [
    {
      step_type: 'core.set_values',
      title: 'Change fields',
      status: 'Success',
      message: 'priority',
      changes: [{ field: 'priority', before: 'Low', after: 'High' }],
      effects: [{ kind: 'webhook', text: 'Webhook “w”: POST https://hooks.example.com/t1', body: '{}' }],
    },
    { step_type: 'core.doc_action', title: 'Run a document action', status: 'Skipped', message: 'Not run in a trial' },
  ],
}

let w: VueWrapper | undefined
afterEach(() => {
  w?.unmount()
  vi.clearAllMocks()
  state.report = null
  state.error = null
})

function mountIt(props: { automation: string; doctype?: string | null }) {
  w = mount(AutomationTrial, { props, global: { plugins: [i18n] }, attachTo: document.body })
  return w
}

const runButton = (w: VueWrapper) => w.findAll('button').find((b) => b.text().includes('Run the trial'))!

describe('AutomationTrial dialog', () => {
  it('needs a document before it runs, then shows each step', async () => {
    state.report = REPORT
    const w = mountIt({ automation: 'a1', doctype: 'ToDo' })
    expect(runButton(w).attributes('disabled')).toBeDefined()

    await w.find('[data-test="doc"]').setValue('t1')
    await runButton(w).trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith('/api/v1/method/grunt.automation.api.trial_run', {
      automation: 'a1',
      doc_name: 't1',
    })
    const text = w.text()
    expect(text).toContain('The condition does not hold for this document')
    expect(text).toContain('Change fields')
    expect(text).toContain('priority: Low → High')
    expect(text).toContain('https://hooks.example.com/t1')
    expect(text).toContain('Not run in a trial')
  })

  it('a scheduled automation runs without a document', async () => {
    state.report = { ...REPORT, doctype: null, doc_name: null, condition: { holds: true, error: null } }
    const w = mountIt({ automation: 'a1', doctype: null })
    expect(w.find('[data-test="doc"]').exists()).toBe(false)
    await runButton(w).trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith('/api/v1/method/grunt.automation.api.trial_run', {
      automation: 'a1',
      doc_name: null,
    })
    expect(w.text()).not.toContain('The condition does not hold')
  })

  it('another document clears the report of the previous one', async () => {
    state.report = REPORT
    const w = mountIt({ automation: 'a1', doctype: 'ToDo' })
    await w.find('[data-test="doc"]').setValue('t1')
    await runButton(w).trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Change fields')

    await w.find('[data-test="doc"]').setValue('t2')
    await flushPromises()
    expect(w.text()).not.toContain('Change fields')
  })

  it('drops an answer that comes after another document was chosen', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.post).mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
    const w = mountIt({ automation: 'a1', doctype: 'ToDo' })
    await w.find('[data-test="doc"]').setValue('t1')
    await runButton(w).trigger('click')
    await w.find('[data-test="doc"]').setValue('t2')
    answer({ data: { data: REPORT } })
    await flushPromises()
    expect(w.text()).not.toContain('Change fields')
    expect(runButton(w).attributes('disabled')).toBeUndefined()
  })

  it('shows the server error', async () => {
    state.error = { response: { data: { error: { message: 'Choose a document' } } } }
    const w = mountIt({ automation: 'a1', doctype: null })
    await runButton(w).trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Choose a document')
  })
})
