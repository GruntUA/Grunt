import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { registerFieldAppearance } from '@/core/fieldAppearances'
import FieldRenderer from '../FieldRenderer.vue'
import type { DocField } from '@/types'

const global = { plugins: [createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false })] }

registerFieldAppearance({
  name: 'test/fake', label: 'Fake', icon: 'x', types: ['Check'],
  component: async () => ({ props: ['field', 'modelValue', 'disabled', 'error', 'doc'], template: '<i data-fake>{{ modelValue }}</i>' }),
})

async function render(extra: Partial<DocField> = {}) {
  const field = { fieldname: 'ok', label: 'Agreed', fieldtype: 'Check', ...extra } as DocField
  const w = mount(FieldRenderer, { props: { field, modelValue: true }, global })
  await vi.dynamicImportSettled()
  await flushPromises()
  return w
}

describe('FieldRenderer: appearance', () => {
  it("draws the type's own component without one", async () => {
    const w = await render()
    expect(w.find('[data-fake]').exists()).toBe(false)
    expect(w.find('[role="checkbox"]').exists()).toBe(true)
    expect(w.attributes('role')).toBeUndefined() // the checkbox labels itself
  })

  it('draws the appearance, with a label it does not draw itself', async () => {
    const w = await render({ appearance: 'test/fake' })
    expect(w.find('[data-fake]').text()).toBe('true')
    expect(w.attributes('role')).toBe('group')
    expect(w.text()).toContain('Agreed')
  })

  it('follows a script that changes it', async () => {
    const w = await render()
    await w.setProps({ field: { ...w.props('field'), appearance: 'test/fake' } })
    await flushPromises()
    expect(w.find('[data-fake]').exists()).toBe(true)
  })

  it("falls back to the type's component when it is not there", async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const w = await render({ appearance: 'gone/app' })
    expect(w.find('[role="checkbox"]').exists()).toBe(true)
    expect(warn).toHaveBeenCalledOnce()
    warn.mockRestore()
  })
})
