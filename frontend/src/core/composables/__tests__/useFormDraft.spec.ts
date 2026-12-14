import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { computed, defineComponent, h, nextTick, ref } from 'vue'
import { mount } from '@vue/test-utils'

import { loadFormDraft, useFormDraft } from '../useFormDraft'

function setup() {
  const form = ref<Record<string, unknown>>({ title: 'A' })
  const baseline = JSON.stringify(form.value)
  const isDirty = computed(() => JSON.stringify(form.value) !== baseline)
  const wrapper = mount(defineComponent({
    setup() {
      useFormDraft({ doctype: 'Case', id: 'C-1', form, isDirty })
      return () => h('div')
    },
  }))
  return { form, wrapper }
}

describe('useFormDraft - autosave', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('writes the draft after a pause in typing', async () => {
    const { form } = setup()
    form.value.title = 'B'
    await nextTick()
    expect(loadFormDraft('Case', 'C-1')).toBeNull()
    vi.advanceTimersByTime(800)
    expect(loadFormDraft('Case', 'C-1')?.data.title).toBe('B')
  })

  it('writes the latest edits at once when the page goes away', async () => {
    const { form } = setup()
    form.value.title = 'B'
    await nextTick()
    window.dispatchEvent(new Event('pagehide'))
    expect(loadFormDraft('Case', 'C-1')?.data.title).toBe('B')
  })

  it('writes the latest edits at once when the tab is hidden', async () => {
    const { form } = setup()
    form.value.title = 'B'
    await nextTick()
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    expect(loadFormDraft('Case', 'C-1')?.data.title).toBe('B')
  })

  it('writes nothing for a clean form', async () => {
    setup()
    window.dispatchEvent(new Event('pagehide'))
    expect(loadFormDraft('Case', 'C-1')).toBeNull()
  })

  it('stops listening once the form is gone', async () => {
    const { form, wrapper } = setup()
    form.value.title = 'B'
    await nextTick()
    wrapper.unmount()
    window.dispatchEvent(new Event('pagehide'))
    expect(loadFormDraft('Case', 'C-1')).toBeNull()
  })
})
