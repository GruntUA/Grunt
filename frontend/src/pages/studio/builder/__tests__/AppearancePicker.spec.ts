import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { ref } from 'vue'
import { registerFieldAppearance, typeChangePatch } from '@/core/fieldAppearances'
import { PROPERTY_FIELD_KEY, PROPERTY_UPDATE_KEY } from '@/core/composables/usePropertyEditor'
import { Select } from '@/components/ui/select'
import AppearancePicker from '../sections/AppearancePicker.vue'
import type { DocField } from '@/types'

const component = async () => ({ template: '<i/>' })
registerFieldAppearance({ name: 'test/one', label: 'One', icon: 'x', types: ['Fake'], component })
registerFieldAppearance({ name: 'test/range', label: 'Range', icon: 'x', types: ['Fake', 'Fake2'], requires: ['min_value', 'max_value'], component })

const field = (fieldtype: string, extra: Partial<DocField> = {}) =>
  ({ fieldname: 'f', label: 'F', fieldtype, ...extra }) as DocField

let w: VueWrapper | undefined
afterEach(() => w?.unmount())

function picker(f: DocField) {
  const update = vi.fn()
  w = mount(AppearancePicker, {
    global: {
      plugins: [createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false, messages: { en: { '{name} (not available)': '{name} (not available)', 'Set first: {fields}': 'Set first: {fields}' } } })],
      provide: { [PROPERTY_FIELD_KEY as symbol]: ref(f), [PROPERTY_UPDATE_KEY as symbol]: update },
      // Options are drawn in place, not in a popup.
      stubs: { SelectContent: { template: '<div><slot/></div>' }, SelectItem: { props: ['value'], template: '<div data-option><slot/></div>' } },
    },
  })
  return { w, update, options: () => w!.findAll('[data-option]').map((o) => o.text()) }
}

describe('AppearancePicker', () => {
  it('is hidden for a type with only its default', () => {
    expect(picker(field('Nothing')).w.findComponent(Select).exists()).toBe(false)
  })

  it('offers the default and what fits the type', () => {
    expect(picker(field('Fake')).options()).toEqual(['Default', 'One', 'Range'])
    w!.unmount()
    expect(picker(field('Fake2')).options()).toEqual(['Default', 'Range'])
  })

  it('writes the name, and null for the default', () => {
    const { w, update } = picker(field('Fake', { appearance: 'test/one' }))
    const select = w.findComponent(Select)
    expect(select.props('modelValue')).toBe('test/one')
    select.vm.$emit('update:modelValue', 'test/range')
    select.vm.$emit('update:modelValue', 'default')
    expect(update.mock.calls).toEqual([['appearance', 'test/range'], ['appearance', null]])
  })

  it('keeps showing a stored one that is gone', () => {
    expect(picker(field('Nothing', { appearance: 'gone/app' })).options()).toContain('gone/app (not available)')
  })

  it('names the properties to set first', () => {
    expect(picker(field('Fake', { appearance: 'test/range', min_value: 0 })).w.text()).toContain('Set first: Max')
  })
})

describe('typeChangePatch', () => {
  it('drops an appearance the new type has no use for', () => {
    expect(typeChangePatch(field('Fake', { appearance: 'test/one' }), 'Data')).toEqual({ fieldtype: 'Data', appearance: null })
    expect(typeChangePatch(field('Fake', { appearance: 'test/range' }), 'Fake2')).toEqual({ fieldtype: 'Fake2' })
    expect(typeChangePatch(field('Fake'), 'Data')).toEqual({ fieldtype: 'Data' })
  })

  it('drops a deletion rule the new type cannot follow', () => {
    const link = (on_delete: DocField['on_delete']) => field('Link', { on_delete })
    expect(typeChangePatch(link('clear'), 'Data')).toEqual({ fieldtype: 'Data', on_delete: null })
    expect(typeChangePatch(link('cascade'), 'MultiLink')).toEqual({ fieldtype: 'MultiLink', on_delete: null })
    expect(typeChangePatch(link('clear'), 'MultiLink')).toEqual({ fieldtype: 'MultiLink' })
  })
})
