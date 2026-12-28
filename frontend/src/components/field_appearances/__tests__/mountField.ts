import { mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import type { DocField } from '@/types'

// jsdom lacks it; reka's slider measures its thumb.
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

// jsdom has no active pointers to capture; the slider asks for one.
Element.prototype.setPointerCapture = () => {}
Element.prototype.hasPointerCapture = () => false

const messages = { en: { 'Rate {n}': 'Rate {n}' } }

export const docField = (fieldtype: string, extra: Partial<DocField> = {}) =>
  ({ fieldname: 'f', label: 'Field', fieldtype, ...extra }) as DocField

/** Mounts a field component as a form does: an emitted value comes back as the model. */
export function mountField(cmp: any, field: DocField, modelValue: unknown, options: Record<string, unknown> = {}) {
  const { provide, ...props } = options as { provide?: Record<symbol, unknown> }
  const w: VueWrapper<any> = mount(cmp, {
    attachTo: document.body,
    props: {
      field, modelValue, ...props,
      'onUpdate:modelValue': (v: unknown) => w.setProps({ modelValue: v }),
    },
    global: { plugins: [createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false, messages })], provide },
  })
  const emitted = () => (w.emitted('update:modelValue') ?? []).map((e) => e[0])
  return { w, emitted }
}
