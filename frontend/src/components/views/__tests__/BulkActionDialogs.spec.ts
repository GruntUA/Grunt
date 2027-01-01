import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'

const api = vi.hoisted(() => ({ getDeleteImpact: vi.fn() }))
vi.mock('@/core/api/docs', () => ({ docsApi: api }))
vi.mock('@/components/fields/Link/Link.vue', () => ({ default: { template: '<i/>' } }))

import i18n from '@/plugins/i18n'
import { LIST_BULK_UI } from '@/core/composables/useListBulkUi'
import BulkActionDialogs from '../BulkActionDialogs.vue'

let w: VueWrapper | undefined
afterEach(() => w?.unmount())

describe('BulkActionDialogs: delete', () => {
  it('deletes the documents it has shown, not a selection that grew meanwhile', async () => {
    api.getDeleteImpact.mockResolvedValue({ total: 0, blocked: false, groups: [] })
    const request = ref<string | null>(null)
    w = mount(BulkActionDialogs, {
      props: { count: 1, doctype: 'Task', selectedIds: ['T-1'] },
      attachTo: document.body,
      global: { plugins: [i18n], provide: { [LIST_BULK_UI as symbol]: { request } } },
    })
    request.value = 'delete'
    await flushPromises()
    await w.setProps({ count: 2, selectedIds: ['T-1', 'T-2'] })
    const button = [...document.querySelectorAll('[role=dialog] button')]
      .find((b) => b.textContent?.trim() === 'Delete') as HTMLButtonElement
    button.click()
    await flushPromises()
    expect(w.emitted('delete')).toEqual([[{}, ['T-1']]])
  })
})
