import { describe, it, expect, afterEach, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import i18n from '@/plugins/i18n'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { DocType, GruntDocument } from '@/types'

const api = vi.hoisted(() => ({
  getTimeline: vi.fn(),
  getReactionChoices: vi.fn(async () => []),
}))
vi.mock('@/core/api/docs', async (orig) => ({
  ...(await orig<typeof import('@/core/api/docs')>()),
  docsApi: api,
}))
vi.mock('@/core/composables/useDialog', () => ({ useDialog: () => ({}) }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ user: { id: 'me@x', email: 'me@x' }, hasPerm: () => false }) }))

import SidebarTimeline from '../SidebarTimeline.vue'

const doctype = { name: 'Case', fields: [], workflow_state_field: 'state' } as unknown as DocType
const AT = '2026-12-06T10:00:00Z'

let w: VueWrapper | undefined
afterEach(() => w?.unmount())

async function mountWith(items: unknown[]) {
  api.getTimeline.mockResolvedValue(items)
  const document = { name: 'C-1', modified_at: AT } as unknown as GruntDocument
  const Timeline = defineComponent({
    setup: () => () => h(TooltipProvider, () => h(SidebarTimeline, { doctype, document })),
  })
  w = mount(Timeline, { global: { plugins: [i18n] } })
  await flushPromises()
  await new Promise((r) => setTimeout(r, 350))
  await flushPromises()
  return w
}

describe('SidebarTimeline - change source', () => {
  it('a workflow step made through an integration keeps its source', async () => {
    const w = await mountWith([
      { id: 'a1', type: 'activity', action: 'Workflow', user: 'u1', user_name: 'Ivan', created_at: AT, content: 'Approve' },
      {
        id: 'v1',
        type: 'version',
        user: 'u1',
        user_name: 'Ivan',
        created_at: AT,
        source: 'idoc',
        source_title: 'айДок',
        changes: [{ field: 'state', old: 'Draft', new: 'Approved' }],
      },
    ])
    expect(w.text()).toContain('Ivan, via айДок')
  })

  it('a second state change in the same moments does not take the first step\'s source', async () => {
    const LATER = '2026-12-06T10:00:05Z'
    const w = await mountWith([
      { id: 'a1', type: 'activity', action: 'Workflow', user: 'u1', user_name: 'Ivan', created_at: AT, content: 'Approve' },
      { id: 'v1', type: 'version', user: 'u1', user_name: 'Ivan', created_at: AT, changes: [{ field: 'state', old: 'Draft', new: 'Approved' }] },
      { id: 'a2', type: 'activity', action: 'Workflow', user: 'u1', user_name: 'Ivan', created_at: LATER, content: 'Close' },
      {
        id: 'v2', type: 'version', user: 'u1', user_name: 'Ivan', created_at: LATER, source: 'idoc',
        changes: [{ field: 'state', old: 'Approved', new: 'Closed' }],
      },
    ])
    const labels = w.text().match(/Ivan(, via idoc)?/g)
    expect(labels).toEqual(['Ivan, via idoc', 'Ivan'])
  })
})

describe('SidebarTimeline - restore', () => {
  it('names the version the document was restored to', async () => {
    const w = await mountWith([
      { id: 'a1', type: 'activity', action: 'Restore', user: 'u1', user_name: 'Ivan', created_at: AT, details: { to_version: 3 } },
    ])
    expect(w.text()).toContain('restored version 3')
  })
})
