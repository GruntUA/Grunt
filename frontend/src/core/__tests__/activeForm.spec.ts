import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { defineComponent, h } from 'vue'

import { createActionRegistry } from '@/core/actions'
import { activeForm, useActiveForm } from '@/core/activeForm'
import type { FormProxy } from '@/core/scripting/executor'

const Form = defineComponent({
  props: { id: { type: String, required: true } },
  setup(props) {
    useActiveForm({
      doctype: 'Letter',
      id: props.id,
      actions: createActionRegistry(() => ({}) as FormProxy, { confirm: async () => true }),
    })
    return () => h('div')
  },
})

it('is the mounted form; an older one unmounting later does not drop it', () => {
  const first = mount(Form, { props: { id: 'l1' } })
  expect(activeForm.value?.id).toBe('l1')
  const second = mount(Form, { props: { id: 'l2' } })
  first.unmount()
  expect(activeForm.value?.id).toBe('l2')
  second.unmount()
  expect(activeForm.value).toBeNull()
})
