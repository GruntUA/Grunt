import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'

const api = vi.hoisted(() => ({
  listFor: vi.fn(),
  accept: vi.fn(async (names: string[]) => ({ accepted: names, stale: [], errors: {} })),
  reject: vi.fn(async (names: string[]) => names.length),
}))
vi.mock('@/core/api/suggestions', () => ({ suggestionsApi: api }))
const toast = vi.hoisted(() => ({ error: vi.fn(), warning: vi.fn(), success: vi.fn() }))
vi.mock('@/core/composables/useToast', () => ({ toast }))

import i18n from '@/plugins/i18n'
import SuggestionsPanel from '../SuggestionsPanel.vue'

const POSITION = {
  name: 's1',
  kind: 'Update',
  fields: ['position'],
  labels: { position: 'Position' },
  current_value: { position: 'Clerk' },
  proposed_value: { position: 'Head' },
  note: null,
  source: 'idoc',
  created_at: '2026-12-06',
}
const DEPARTMENT = {
  ...POSITION,
  name: 's2',
  fields: ['department'],
  labels: { department: 'Department' },
  current_value: { department: 'HR' },
  proposed_value: { department: 'Staff' },
}
const DISMISSAL = {
  ...POSITION,
  name: 's3',
  fields: ['dismissal_date', 'status'],
  labels: { status: 'Status', dismissal_date: 'Dismissed on' },
  current_value: { status: 'Active', dismissal_date: null },
  proposed_value: { status: 'Dismissed', dismissal_date: null },
}
const NOTE = { ...POSITION, name: 'n1', kind: 'Note', fields: [], labels: {}, current_value: null, proposed_value: null, note: 'Login gone' }

let w: VueWrapper | undefined
afterEach(() => {
  w?.unmount()
  vi.clearAllMocks()
})

async function mountWith(rows: unknown[], props: Record<string, unknown> = {}) {
  api.listFor.mockResolvedValue(rows)
  w = mount(SuggestionsPanel, {
    props: { doctype: 'Employee', docId: 'e1', ...props },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  return w
}

function button(w: VueWrapper, label: string, row?: string) {
  const scope = row ? w.find(`[data-suggestion="${row}"]`) : w
  return scope.findAll('button').find((b) => b.text() === label || b.attributes('aria-label') === label)!
}

describe('SuggestionsPanel', () => {
  it('names the source by its app title', async () => {
    await mountWith([{ ...POSITION, source_title: 'айДок' }])
    expect(w!.text()).toContain('айДок')
    expect(w!.text()).not.toContain('idoc')
  })

  it('shows old → new for each field', async () => {
    const w = await mountWith([POSITION])
    expect(api.listFor).toHaveBeenCalledWith('Employee', 'e1')
    const row = w.find('[data-suggestion="s1"]').text()
    expect(row).toContain('Position')
    expect(row).toContain('Clerk')
    expect(row).toContain('Head')
  })

  it('renders nothing without suggestions', async () => {
    const w = await mountWith([])
    expect(w.find('[data-suggestion]').exists()).toBe(false)
    expect(w.text()).toBe('')
  })

  it('accept sends the suggestion and reports applied', async () => {
    const w = await mountWith([POSITION])
    await button(w, 'Accept', 's1').trigger('click')
    await flushPromises()
    expect(api.accept).toHaveBeenCalledWith(['s1'])
    expect(w.emitted('applied')).toHaveLength(1)
  })

  it('accept all is one call with every complete update', async () => {
    const w = await mountWith([POSITION, DEPARTMENT, DISMISSAL, NOTE])
    await button(w, 'Accept all').trigger('click')
    await flushPromises()
    expect(api.accept).toHaveBeenCalledTimes(1)
    expect(api.accept).toHaveBeenCalledWith(['s1', 's2'])
  })

  it('reject sends the suggestion', async () => {
    const w = await mountWith([POSITION])
    await button(w, 'Reject', 's1').trigger('click')
    await flushPromises()
    expect(api.reject).toHaveBeenCalledWith(['s1'])
    expect(w.emitted('applied')).toHaveLength(1)
  })

  it('a note is dismissed with "Got it"', async () => {
    const w = await mountWith([NOTE])
    expect(w.find('[data-suggestion="n1"]').text()).toContain('Login gone')
    await button(w, 'Got it', 'n1').trigger('click')
    await flushPromises()
    expect(api.reject).toHaveBeenCalledWith(['n1'])
  })

  it('a group with an unknown value fills the form instead of saving', async () => {
    const w = await mountWith([DISMISSAL])
    expect(button(w, 'Accept', 's3')).toBeUndefined()
    await button(w, 'Fill in the form', 's3').trigger('click')
    expect(w.emitted('fill')?.[0]).toEqual([{ status: 'Dismissed' }])
    expect(api.accept).not.toHaveBeenCalled()
  })

  it('shows the document\'s live value as the current one', async () => {
    const w = await mountWith([POSITION], { document: { position: 'Driver' } })
    const row = w.find('[data-suggestion="s1"]').text()
    expect(row).toContain('Driver')
    expect(row).not.toContain('Clerk')
  })

  it('reports the loaded suggestions', async () => {
    const w = await mountWith([POSITION, NOTE])
    expect(w.emitted('loaded')?.at(-1)).toEqual([[POSITION, NOTE]])
  })

  it('accepting with unsaved edits in the form asks to save first', async () => {
    const w = await mountWith([POSITION], { dirty: true })
    await button(w, 'Accept', 's1').trigger('click')
    await flushPromises()
    expect(api.accept).not.toHaveBeenCalled()
    expect(toast.warning).toHaveBeenCalledWith('Save or discard your changes in the form first')
  })

  it('a rejection that did not happen is reported', async () => {
    api.reject.mockResolvedValueOnce(0)
    const w = await mountWith([POSITION])
    await button(w, 'Reject', 's1').trigger('click')
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith(
      'Could not reject: you may not change this document, or the suggestion is closed',
    )
    expect(w.emitted('applied')).toBeUndefined()
  })
})
