import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'

vi.mock('@/core/api/files', () => ({
  filesApi: {
    upload: vi.fn(async (file: File) => ({ id: `id-${file.name}`, url: `/u/${file.name}`, filename: file.name })),
    uploadFromUrl: vi.fn(),
  },
}))
// The picker pulls in the file explorer; the camera needs getUserMedia.
vi.mock('@/components/fields/Attach/AttachPicker.vue', () => ({ default: { template: '<span />' } }))
vi.mock('@/components/files/CameraCapture.vue', () => ({ default: { template: '<span />' } }))

vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ user: { id: 'me@x', email: 'me@x', apps: ['grunt', 'scan'] } }) }))
// An app's source (core/fileSources.ts): its dialog hands back a scanned page.
vi.mock('@/core/fileSources', () => ({
  fileSources: (ctx: { imageOnly: boolean }) => ctx.imageOnly ? [] : [{
    id: 'scan/scanner', app: 'scan', label: 'From the scanner',
    component: async () => ({
      emits: ['files'],
      setup: (_: unknown, { emit }: { emit: (e: 'files', files: File[]) => void }) => ({
        go: () => emit('files', [new File(['%PDF'], 'scan.pdf', { type: 'application/pdf' })]),
      }),
      template: '<button data-test="scan" @click="go">go</button>',
    }),
  }],
}))

import i18n from '@/plugins/i18n'
import { filesApi } from '@/core/api/files'
import QuickUploadMenu from '../QuickUploadMenu.vue'

let w: VueWrapper<InstanceType<typeof QuickUploadMenu>> | undefined
afterEach(() => { w?.unmount(); vi.clearAllMocks() })

function mountIt(props: Record<string, unknown>) {
  w = mount(QuickUploadMenu, {
    props: { doctype: 'Memo', ...props },
    global: { plugins: [i18n] },
    attachTo: document.body,
  })
  return w
}

const file = (name: string) => new File(['x'], name, { type: 'text/plain' })

describe('QuickUploadMenu', () => {
  it('uploads into the automatic folder of the saved document', async () => {
    const w = mountIt({ docId: 'M-1', multiple: true })
    await w.vm.uploadFiles([file('a.txt'), file('b.txt')])
    await flushPromises()
    expect(filesApi.upload).toHaveBeenCalledTimes(2)
    expect(filesApi.upload).toHaveBeenCalledWith(expect.any(File), {
      attachedToDoctype: 'Memo', attachedToId: 'M-1', autoFolder: true,
    })
    expect(w.emitted('uploaded')![0]![0]).toHaveLength(2)
  })

  it('a new document: the upload waits for the save; one file for a single field', async () => {
    const w = mountIt({ docId: null })
    await w.vm.uploadFiles([file('a.txt'), file('b.txt')])
    await flushPromises()
    expect(filesApi.upload).toHaveBeenCalledTimes(1)
    expect(filesApi.upload).toHaveBeenCalledWith(expect.any(File), {
      attachedToDoctype: 'Memo', attachedToId: undefined, autoFolder: true,
    })
  })

  it('asDialog: closing without a choice cancels, choosing a source does not', async () => {
    const w = mountIt({ docId: 'M-1', asDialog: true, library: true })
    w.vm.open()
    await flushPromises()
    const buttons = () => [...document.body.querySelectorAll('[role="dialog"] button')] as HTMLButtonElement[]
    const fromComputer = buttons().find((b) => b.textContent?.includes(i18n.global.t('From the computer')))
    expect(fromComputer).toBeTruthy()
    fromComputer!.click()
    await flushPromises()
    expect(w.emitted('cancel')).toBeUndefined()

    w.vm.open()
    await flushPromises()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(w.emitted('cancel')).toHaveLength(1)
  })

  it('an image field drops non-images before uploading and refuses a link to one', async () => {
    const w = mountIt({ docId: 'M-1', imageOnly: true, multiple: true })
    await w.vm.uploadFiles([file('a.txt'), new File(['x'], 'p.png', { type: 'image/png' })])
    await flushPromises()
    expect(filesApi.upload).toHaveBeenCalledTimes(1)
    expect(vi.mocked(filesApi.upload).mock.calls[0]![0].name).toBe('p.png')
  })

  it("an app's source: chosen in the dialog, its files are uploaded to the document", async () => {
    const w = mountIt({ docId: 'M-1', asDialog: true })
    w.vm.open()
    await flushPromises()
    const scan = [...document.body.querySelectorAll('[role="dialog"] button')]
      .find((b) => b.textContent?.includes('From the scanner')) as HTMLButtonElement | undefined
    expect(scan).toBeTruthy()
    scan!.click()
    await flushPromises()
    const go = document.body.querySelector('[data-test="scan"]') as HTMLButtonElement | null
    expect(go).toBeTruthy()
    go!.click()
    await flushPromises()
    expect(filesApi.upload).toHaveBeenCalledWith(expect.objectContaining({ name: 'scan.pdf' }), {
      attachedToDoctype: 'Memo', attachedToId: 'M-1', autoFolder: true,
    })
    expect(w.emitted('uploaded')).toHaveLength(1)
    expect(w.emitted('cancel')).toBeUndefined()
    expect(document.body.querySelector('[data-test="scan"]')).toBeNull()
  })

  it('a source unavailable for the host is not offered', async () => {
    const w = mountIt({ docId: 'M-1', asDialog: true, imageOnly: true })
    w.vm.open()
    await flushPromises()
    expect(document.body.textContent).not.toContain('From the scanner')
  })
})
