import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { reactive } from 'vue'

const h = vi.hoisted(() => ({
  push: vi.fn(),
  /** The recent documents kept on the server. */
  history: vi.fn(async (): Promise<Record<string, unknown>> => ({})),
  // The server matched "Acme" by a field the title doesn't contain.
  search: vi.fn(async () => ({ data: { data: [{ doctype: 'Customer', id: 'c1', display_title: 'Acme Corp' }] } })),
}))

vi.mock('vue-router', () => ({ useRouter: () => ({ push: h.push }) }))
vi.mock('@/core/api/client', () => ({ default: { request: h.search } }))
vi.mock('@/core/composables/useShortcuts', () => ({ useShortcut: () => {} }))
vi.mock('@/core/composables/useToast', () => ({ useToast: () => ({ success: () => {} }) }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => reactive({ logout: async () => {} }) }))
const app = vi.hoisted(() => ({ workspaces: [] as any[] }))
vi.mock('@/stores/app', () => ({
  useAppStore: () => reactive({ workspaces: app.workspaces, active: null, loadAll: async () => {} }),
}))
vi.mock('@/stores/doctype', () => ({
  useDocTypeStore: () => reactive({ doctypes: [{ name: 'Letter', label: 'Letter' }], cache: new Map(), loadAll: async () => {} }),
}))
vi.mock('@/core/api/viewSettings', () => ({
  ANY_DOCTYPE: '*',
  viewSettingsApi: { get: h.history, save: async () => {} },
}))
const ui = vi.hoisted(() => ({ store: null as any }))
vi.mock('@/stores/ui', async () => {
  const { reactive } = await import('vue')
  ui.store = reactive({
    isCommandPaletteOpen: false,
    openCommandPalette() { ui.store.isCommandPaletteOpen = true },
    closeCommandPalette() { ui.store.isCommandPaletteOpen = false },
    toggleCommandPalette() { ui.store.isCommandPaletteOpen = !ui.store.isCommandPaletteOpen },
  })
  return { useUIStore: () => ui.store }
})

import CommandPalette from '../CommandPalette.vue'
import { createActionRegistry } from '@/core/actions'
import { activeForm } from '@/core/activeForm'
import type { FormProxy } from '@/core/scripting/executor'

// jsdom lacks these; reka's dialog and listbox call them.
Element.prototype.scrollIntoView ??= () => {}
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} } as any

const global = { plugins: [createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false })] }

const input = () => document.body.querySelector<HTMLInputElement>('[data-slot="command-input-wrapper"] input')!
const highlighted = () => document.body.querySelector<HTMLElement>('[data-slot="command-item"][data-highlighted]')

/** The last request sent, as text. */
const params = () => JSON.stringify(h.search.mock.lastCall)
const titles = () => [...document.body.querySelectorAll('[data-slot="command-item"]')].map((el) => el.textContent ?? '')
const has = (text: string) => titles().some((title) => title.includes(text))

let w: VueWrapper | undefined
beforeEach(() => {
  app.workspaces = [{ name: 'crm', label: 'CRM', items: [] }]
  localStorage.clear()
  h.search.mockClear()
})
afterEach(() => {
  activeForm.value = null
  w?.unmount()
  document.body.innerHTML = ''
  ui.store.isCommandPaletteOpen = false
  h.push.mockClear()
})

async function open() {
  w = mount(CommandPalette, { attachTo: document.body, global })
  ui.store.openCommandPalette()
  await flushPromises()
}

async function type(text: string) {
  input().value = text
  input().dispatchEvent(new Event('input'))
  await flushPromises()
}

describe('CommandPalette', () => {
  it('highlights the first quick action on open', async () => {
    await open()
    expect(highlighted()?.textContent).toBeTruthy()
  })

  it('keeps server hits the client filter would hide, and opens the first with Enter', async () => {
    await open()
    await type('acm')
    expect(has('Acme Corp')).toBe(true)
    expect(highlighted()?.textContent).toContain('Acme Corp')

    input().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await flushPromises()
    expect(h.push).toHaveBeenCalledWith(expect.stringContaining('c1'))
  })

  it('moves the highlight with the arrow keys', async () => {
    await open()
    const first = highlighted()?.textContent
    input().dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    await flushPromises()
    expect(highlighted()?.textContent).not.toBe(first)
  })
})

const press = async (key: string) => {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
  input().dispatchEvent(event)
  await flushPromises()
  return event
}

describe('CommandPalette: the open form', () => {
  function openForm() {
    const run = vi.fn(() => ui.store.isCommandPaletteOpen)
    const actions = createActionRegistry(() => ({}) as FormProxy, { confirm: async () => true })
    actions.add({ id: 'approve', label: 'Approve it', placement: 'workflow', action: run })
    actions.add({ id: 'delete', label: 'Delete it', placement: 'menu', group: 'danger', action: () => {} })
    activeForm.value = { doctype: 'Letter', id: 'l1', actions }
    return run
  }

  it('lists its actions first and runs one after closing', async () => {
    const run = openForm()
    await open()
    expect(highlighted()?.textContent).toContain('Approve it')
    await press('Enter')
    expect(run).toHaveBeenCalledOnce()
    expect(run).toHaveReturnedWith(false)
  })

  it('shows rename / delete only while searching', async () => {
    openForm()
    await open()
    expect(has('Delete it')).toBe(false)
    await type('delete')
    expect(has('Delete it')).toBe(true)
  })
})

describe('CommandPalette: recent documents', () => {
  const recent = (n: number) => ({ workspace: 'crm', doctype: 'Letter', id: `l${n}`, title: `Invoice ${n}`, ts: 100 - n })
  const save = (...docs: unknown[]) => localStorage.setItem('grunt_recent_docs', JSON.stringify(docs))

  it('lists five, without the open document', async () => {
    save(...[1, 2, 3, 4, 5, 6, 7].map(recent))
    activeForm.value = { doctype: 'Letter', id: 'l1', actions: createActionRegistry(() => ({}) as FormProxy, { confirm: async () => true }) }
    await open()
    expect(titles().filter((title) => title.includes('Invoice'))).toHaveLength(5)
    expect(has('Invoice 1')).toBe(false)
  })

  it('finds one by title, once even when the server finds it too', async () => {
    save(recent(1), recent(2))
    await open()
    h.search.mockResolvedValueOnce({ data: { data: [
      { doctype: 'Letter', id: 'l2', display_title: 'Invoice 2' },
      { doctype: 'Letter', id: 'l8', display_title: 'Reply to 2' },
    ] } })
    await type('invoice 2')
    expect(has('Reply to 2')).toBe(true) // the server's answer is in the list
    expect(titles().filter((title) => title.includes('Invoice'))).toHaveLength(1)
  })

  it('adds the history of other devices to a query already typed', async () => {
    let answer!: (value: Record<string, unknown>) => void
    h.history.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
    await open()
    await type('invoice')
    expect(has('Invoice 3')).toBe(false)
    answer({ recent: [recent(3)] })
    await flushPromises()
    expect(has('Invoice 3')).toBe(true)
  })

  it('keeps the history when no workspaces are loaded', async () => {
    app.workspaces = []
    save(recent(1))
    await open()
    expect(JSON.parse(localStorage.getItem('grunt_recent_docs')!)).toHaveLength(1)
  })
})

describe('CommandPalette: search in one DocType', () => {
  async function scope() {
    await open()
    await type('l')
    while (!highlighted()?.textContent?.includes('Go to list')) await press('ArrowDown')
    await press('Tab')
  }

  it('Tab on a DocType narrows the search, Backspace widens it again', async () => {
    await scope()
    expect(input().value).toBe('')
    expect(document.activeElement).toBe(input())
    expect(document.body.querySelector('[data-scope-tag]')?.textContent).toContain('Letter')
    await type('acm')
    expect(params()).toContain('"doctype":"Letter"')
    expect(has('CRM')).toBe(false)
    await type('')
    await press('Backspace')
    expect(document.body.querySelector('[data-scope-tag]')).toBeNull()
  })

  it('offers the list when nothing is found', async () => {
    await scope()
    h.search.mockResolvedValueOnce({ data: { data: [] } })
    await type('zzz')
    expect(document.body.textContent).toContain('global search')
    await press('Enter')
    expect(h.push).toHaveBeenCalledWith(expect.stringMatching(/Letter\?q=zzz$/))
  })

  it('Tab on anything else changes nothing', async () => {
    await open()
    await type('acm')
    await press('Tab')
    expect(input().value).toBe('acm')
    expect(document.body.querySelector('[data-scope-tag]')).toBeNull()
  })
})

it('CommandPalette drops the late answer to an earlier query', async () => {
  let answer!: (value: any) => void
  await open()
  h.search.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))
  await type('old')
  expect(params()).toContain('"q":"old"')
  await type('acm')
  answer({ data: { data: [{ doctype: 'Customer', id: 'c9', display_title: 'Old one' }] } })
  await flushPromises()
  expect(has('Old one')).toBe(false)
  expect(has('Acme Corp')).toBe(true)
})

it('CommandPalette shows its own matches when the server search fails', async () => {
  vi.spyOn(console, 'error').mockImplementationOnce(() => {})
  await open()
  h.search.mockRejectedValueOnce(new Error('offline'))
  await type('letter')
  expect(params()).toContain('"q":"letter"')
  expect(titles()).toEqual([expect.stringContaining('Go to list')])
})

it('CommandPalette opens a DocType in its own workspace, not in one with a report of that name', async () => {
  app.workspaces = [
    { name: 'stats', label: 'Stats', items: [{ type: 'Report', link_to: 'Letter' }] },
    { name: 'crm', label: 'CRM', items: [{ type: 'DocType', link_to: 'Letter' }] },
  ]
  await open()
  await type('letter')
  await press('Enter')
  expect(h.push).toHaveBeenCalledWith(expect.stringContaining('/crm/Letter'))
})

describe('CommandPalette: a found form action', () => {
  function form(run: () => void) {
    const actions = createActionRegistry(() => ({}) as FormProxy, { confirm: async () => true })
    actions.add({ id: 'approve', label: 'Approve it', placement: 'toolbar', action: run })
    return { doctype: 'Letter', id: 'l1', actions }
  }

  it('does not run once it is gone from the form', async () => {
    const run = vi.fn()
    activeForm.value = form(run)
    await open()
    await type('approve')
    expect(highlighted()?.textContent).toContain('Approve it')
    activeForm.value.actions.remove('approve')
    await press('Enter')
    expect(run).not.toHaveBeenCalled()
  })

  it('does not run on another document opened meanwhile', async () => {
    const [run, other] = [vi.fn(), vi.fn()]
    activeForm.value = form(run)
    await open()
    await type('approve')
    activeForm.value = form(other)
    await press('Enter')
    expect(run).not.toHaveBeenCalled()
    expect(other).not.toHaveBeenCalled()
  })
})
