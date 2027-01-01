import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/core/api', () => ({ metaApi: { list: async () => [] } }))
vi.mock('@/components/DocTypeCombobox.vue', () => ({ default: { template: '<i/>' } }))

import i18n from '@/plugins/i18n'
import { PROPERTY_FIELD_KEY, PROPERTY_UPDATE_KEY } from '@/core/composables/usePropertyEditor'
import { Select } from '@/components/ui/select'
import LinkSection from '../sections/LinkSection.vue'
import type { DocField } from '@/types'

let w: VueWrapper | undefined
afterEach(() => w?.unmount())

function section(extra: Partial<DocField> = {}) {
  const field = { fieldname: 'f', label: 'F', fieldtype: 'Link', options: 'Task', ...extra } as DocField
  const update = vi.fn()
  w = mount(LinkSection, {
    global: {
      plugins: [i18n],
      provide: { [PROPERTY_FIELD_KEY as symbol]: ref(field), [PROPERTY_UPDATE_KEY as symbol]: update },
      stubs: {
        SelectContent: { template: '<div><slot/></div>' },
        SelectItem: { props: ['value', 'disabled'], template: '<div data-option :data-value="value" :data-off="disabled || undefined"/>' },
      },
    },
  })
  const values = () => w!.findAll('[data-option]').map((o) => o.attributes('data-value'))
  return { w, update, values }
}

describe('LinkSection: on_delete', () => {
  it('writes the rule, and null for keeping the link', () => {
    const { w, update } = section({ on_delete: 'ask' })
    expect(w.findComponent(Select).props('modelValue')).toBe('ask')
    w.findComponent(Select).vm.$emit('update:modelValue', 'cascade')
    w.findComponent(Select).vm.$emit('update:modelValue', 'keep')
    expect(update.mock.calls).toEqual([['on_delete', 'cascade'], ['on_delete', null]])
  })

  it('offers no cascade for several links', () => {
    expect(section().values()).toEqual(['keep', 'restrict', 'clear', 'cascade', 'ask'])
    w!.unmount()
    expect(section({ fieldtype: 'MultiLink' }).values()).toEqual(['keep', 'restrict', 'clear', 'ask'])
  })

  it('is not offered where the DocType is not fixed', () => {
    expect(section({ fieldtype: 'DynamicLink', options: 'ref_doctype' }).values()).toEqual([])
  })

  it('a required field cannot be emptied', () => {
    const { w } = section({ required: true })
    expect(w.find('[data-value="clear"]').attributes('data-off')).toBe('true')
  })
})
