import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'

const api = vi.hoisted(() => ({ getDeleteImpact: vi.fn() }))
vi.mock('@/core/api/docs', () => ({ docsApi: api }))
vi.mock('@/components/fields/Link/Link.vue', () => ({ default: { template: '<i/>' } }))

import i18n from '@/plugins/i18n'
import { Checkbox } from '@/components/ui/checkbox'
import { Select } from '@/components/ui/select'
import { useDeleteImpact, type DeleteImpactState } from '@/core/composables/useDeleteImpact'
import DeleteImpactPanel from '../DeleteImpactPanel.vue'

const group = (key: string, policy: string, choices: string[] = []) => ({
  key, policy, choices, doctype: key, label: key, field: 'ref', field_label: 'Ref',
  count: 2, in_child: false, parent_doctype: null,
})
const impact = (...groups: ReturnType<typeof group>[]) => ({
  total: groups.length * 2, blocked: groups.some((g) => g.policy === 'restrict'), groups,
})
const ALL = ['clear', 'cascade', 'keep']

let w: VueWrapper | undefined
afterEach(() => {
  w?.unmount()
  api.getDeleteImpact.mockReset()
})

async function open(...groups: ReturnType<typeof group>[]): Promise<DeleteImpactState> {
  if (groups.length) api.getDeleteImpact.mockResolvedValue(impact(...groups))
  let state!: DeleteImpactState
  w = mount(defineComponent({
    setup() {
      state = useDeleteImpact('Task', ['T-1'])
      return () => h(DeleteImpactPanel, { state })
    },
  }), { global: { plugins: [i18n] } })
  void state.open()
  await flushPromises()
  return state
}

describe('DeleteImpactPanel', () => {
  it('a blocking link keeps Delete disabled until the links are moved', async () => {
    const state = await open(group('A.ref', 'restrict'))
    expect(w!.text()).toContain('Blocks deletion')
    expect(w!.findComponent(Checkbox).exists()).toBe(false)
    state.acknowledged.value = true
    expect(state.canDelete.value).toBe(false)
    state.replaceWith.value = 'T-1'
    expect(state.canDelete.value).toBe(false)
    state.replaceWith.value = 'T-2'
    expect(state.canDelete.value).toBe(true)
    expect(state.options.value).toEqual({ replaceWith: 'T-2' })
  })

  it('a choice is needed, sent and followed by a fresh impact', async () => {
    const state = await open(group('A.ref', 'ask', ALL))
    expect(state.canDelete.value).toBe(false)

    api.getDeleteImpact.mockResolvedValue(impact(group('A.ref', 'clear', ALL)))
    w!.findComponent(Select).vm.$emit('update:modelValue', 'clear')
    await flushPromises()
    expect(api.getDeleteImpact).toHaveBeenLastCalledWith('Task', ['T-1'], { 'A.ref': 'clear' })
    expect(w!.findComponent(Checkbox).exists()).toBe(false)
    expect(state.canDelete.value).toBe(true)
    expect(state.options.value).toEqual({ linkActions: { 'A.ref': 'clear' } })
  })

  it.each(['cascade', 'keep'])('%s needs the checkbox', async (policy) => {
    const state = await open(group('A.ref', policy))
    expect(state.canDelete.value).toBe(false)
    w!.findComponent(Checkbox).vm.$emit('update:modelValue', true)
    expect(state.canDelete.value).toBe(true)
  })

  it('emptied links alone need nothing', async () => {
    const state = await open(group('A.ref', 'clear'))
    expect(state.canDelete.value).toBe(true)
  })

  it('a failed check offers a retry, not a blind delete', async () => {
    api.getDeleteImpact.mockRejectedValueOnce(new Error('down'))
    const state = await open()
    expect(state.canDelete.value).toBe(false)
    api.getDeleteImpact.mockResolvedValue(impact())
    await w!.find('button').trigger('click')
    await flushPromises()
    expect(state.canDelete.value).toBe(true)
  })

  it('a replacement being deleted itself is refused even without links', async () => {
    const state = await open(group('A.ref', 'clear'))
    state.replaceWith.value = 'T-1'
    expect(state.canDelete.value).toBe(false)
  })

  it('the consequences cannot be accepted while they are being read again', async () => {
    const state = await open(group('A.ref', 'ask', ALL), group('B.ref', 'keep'))
    let answer!: (v: unknown) => void
    api.getDeleteImpact.mockReturnValue(new Promise((r) => { answer = r }))
    w!.findComponent(Select).vm.$emit('update:modelValue', 'cascade')
    await flushPromises()
    expect(w!.findComponent(Checkbox).props('disabled')).toBe(true)
    state.acknowledged.value = true
    answer(impact(group('A.ref', 'cascade', ALL), group('C.ref', 'keep')))
    await flushPromises()
    expect(w!.findComponent(Checkbox).props('disabled')).toBe(false)
    expect(state.acknowledged.value).toBe(false)
    expect(state.canDelete.value).toBe(false)
  })

  it('keeps to the documents it was opened for', async () => {
    api.getDeleteImpact.mockResolvedValue(impact(group('A.ref', 'ask', ALL)))
    const selected = ref(['T-1'])
    const state = useDeleteImpact('Task', selected)
    await state.open()
    selected.value = ['T-1', 'T-2']
    await state.choose('A.ref', 'clear')
    expect(api.getDeleteImpact).toHaveBeenLastCalledWith('Task', ['T-1'], { 'A.ref': 'clear' })
    expect(state.names.value).toEqual(['T-1'])
  })

  it('a late answer of a closed dialog is ignored', async () => {
    let answer!: (v: unknown) => void
    api.getDeleteImpact.mockReturnValue(new Promise((r) => { answer = r }))
    const state = await open()
    state.reset()
    answer(impact(group('A.ref', 'restrict')))
    await flushPromises()
    expect(state.groups.value).toEqual([])
  })
})
