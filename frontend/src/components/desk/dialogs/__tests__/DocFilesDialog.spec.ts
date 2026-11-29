import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import type { DocumentFiles } from '@/core/api/files'

const state = vi.hoisted(() => ({ data: null as unknown }))

vi.mock('@/core/api/files', () => ({
  filesApi: {
    documentFiles: vi.fn(async () => state.data),
    detach: vi.fn(async () => undefined),
    attach: vi.fn(async () => undefined),
    upload: vi.fn(),
    uploadFromUrl: vi.fn(),
  },
}))

// The menu of sources pulls in the file explorer; its own behaviour isn't tested here.
vi.mock('@/components/files/QuickUploadMenu.vue', () => ({
  default: { name: 'QuickUploadMenu', template: '<span />' },
}))

import i18n, { tn } from '@/plugins/i18n'
import { filesApi } from '@/core/api/files'
import { TooltipProvider } from '@/components/ui/tooltip'
import DocFilesDialog from '../DocFilesDialog.vue'

const Host = defineComponent({
  setup: () => () => h(TooltipProvider, () => h(DocFilesDialog, { doctype: 'Memo', docId: 'M-1' })),
})

function files(canAttach: boolean): DocumentFiles {
  const base = {
    content_type: 'text/plain', size_bytes: 1024, uploaded_by: 'ann@example.com',
    uploaded_by_name: 'Ann Test', created_at: '2026-11-27T10:00:00Z', thumbnail_url: null,
  }
  return {
    can_attach: canAttach,
    items: [
      { ...base, id: 'f1', url: '/f1', filename: 'loose.txt', in_field: false },
      { ...base, id: 'f2', url: '/f2', filename: 'scan.pdf', in_field: true },
    ],
  }
}

let w: VueWrapper | undefined
afterEach(() => { w?.unmount(); vi.clearAllMocks() })

async function mountIt(canAttach: boolean) {
  state.data = files(canAttach)
  w = mount(Host, {
    global: { plugins: [i18n] },
    attachTo: document.body,
  })
  await flushPromises()
  return w
}

const detachButtons = (w: VueWrapper) => w.findAll('button').filter((b) => b.attributes('aria-label') === i18n.global.t('Detach'))

describe('DocFilesDialog', () => {
  it('lists the files, marks the one in a field and offers detaching only the other', async () => {
    const w = await mountIt(true)
    expect(filesApi.documentFiles).toHaveBeenCalledWith('Memo', 'M-1')
    expect(w.text()).toContain('loose.txt')
    expect(w.text()).toContain('scan.pdf')
    expect(w.text()).toContain(i18n.global.t('In a field'))
    expect(detachButtons(w)).toHaveLength(1)
    expect(w.text()).toContain(i18n.global.t('Add'))
  })

  it('a reader sees the files without add / detach', async () => {
    const w = await mountIt(false)
    expect(detachButtons(w)).toHaveLength(0)
    expect(w.findAll('button').some((b) => b.text().includes(i18n.global.t('Add')))).toBe(false)
  })

  it('detaching asks first, then drops the file from the list', async () => {
    const w = await mountIt(true)
    await detachButtons(w)[0]!.trigger('click')
    await flushPromises()
    const confirm = [...document.body.querySelectorAll('button')].find(
      (b) => b.textContent?.trim() === i18n.global.t('Detach'),
    )
    expect(confirm).toBeTruthy()
    confirm!.click()
    await flushPromises()
    expect(filesApi.detach).toHaveBeenCalledWith('f1')
    expect(w.text()).not.toContain('loose.txt')
  })

  it('a failed load offers a retry, not «no files»', async () => {
    vi.mocked(filesApi.documentFiles).mockRejectedValueOnce(new Error('boom'))
    const w = await mountIt(true)
    expect(w.text()).toContain(i18n.global.t('Could not load the files'))
    expect(w.text()).not.toContain(i18n.global.t('No files yet'))
    const retry = w.findAll('button').find((b) => b.text().includes(i18n.global.t('Retry')))!
    await retry.trigger('click')
    await flushPromises()
    expect(w.text()).toContain('loose.txt')
  })

  it('a detach that lands during a Retry still ends the loading', async () => {
    const w = await mountIt(true)
    let finishDetach!: () => void
    vi.mocked(filesApi.detach).mockImplementationOnce(
      () => new Promise<undefined>((r) => { finishDetach = () => r(undefined) }),
    )
    await detachButtons(w)[0]!.trigger('click')
    await flushPromises()
    ;[...document.body.querySelectorAll('button')]
      .find((b) => b.textContent?.trim() === i18n.global.t('Detach'))!
      .click()
    await flushPromises()

    // A background reload fails while the detach is pending → Retry.
    vi.mocked(filesApi.documentFiles).mockRejectedValueOnce(new Error('boom'))
    w.findComponent({ name: 'QuickUploadMenu' }).vm.$emit('uploaded', [])
    await flushPromises()
    let finishRetry!: () => void
    vi.mocked(filesApi.documentFiles).mockImplementationOnce(
      () => new Promise((r) => { finishRetry = () => r(files(true)) }),
    )
    await w.findAll('button').find((b) => b.text().includes(i18n.global.t('Retry')))!.trigger('click')

    state.data = { ...files(true), items: files(true).items.filter((f) => f.id !== 'f1') }
    finishDetach()
    await flushPromises()
    finishRetry()
    await flushPromises()
    expect(w.text()).toContain('scan.pdf')
    expect(w.text()).not.toContain('loose.txt')
  })

  it('counts files with the plural form', async () => {
    const w = await mountIt(true)
    expect(w.text()).toContain(tn('{n} file', '{n} files', 2))
  })
})

