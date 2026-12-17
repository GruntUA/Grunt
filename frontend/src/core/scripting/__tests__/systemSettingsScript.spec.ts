import { describe, it, expect, vi, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const script = readFileSync(resolve(__dirname, '../../../../../grunt/site/doctypes/SystemSettings/SystemSettings.js'), 'utf8')
const request = vi.fn(async (_cfg: unknown) => ({ data: { data: { queued: true } } }))

vi.mock('@/core/api/client', () => ({
  default: {
    request: (cfg: { url: string }) => cfg.url.endsWith('.get_client_scripts')
      ? { data: { data: [{ name: 'grunt:SystemSettings.js', script }] } }
      : request(cfg),
  },
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ user: { id: 'a@x', email: 'a@x' } }) }))

import { clearScriptCache, createGruntProxy, executeClientScripts, type FormProxy } from '../executor'

function frm(dirty: boolean) {
  return { is_dirty: dirty, save: vi.fn(async () => {}), doc: {} } as unknown as FormProxy & { save: ReturnType<typeof vi.fn> }
}

const click = (field: string) => ({ field, value: Date.now(), oldValue: undefined })

describe('SystemSettings «Compress existing images»', () => {
  beforeEach(() => { request.mockClear(); clearScriptCache() })

  it('queues the task after confirmation', async () => {
    const alerts: string[] = []
    const proxy = createGruntProxy({ confirm: async () => true, showAlert: (m) => alerts.push(m) })
    const form = frm(true)
    await executeClientScripts('SystemSettings', 'on_change', form, proxy, click('compress_existing_images'))
    expect(request).toHaveBeenCalledWith({
      url: '/api/v1/method/grunt.storage.images.start_compression',
      method: 'POST',
      data: {},
    })
    expect(alerts).toHaveLength(1)
  })

  it('does nothing when not confirmed or for other fields', async () => {
    const proxy = createGruntProxy({ confirm: async () => false })
    await executeClientScripts('SystemSettings', 'on_change', frm(false), proxy, click('compress_existing_images'))
    await executeClientScripts('SystemSettings', 'on_change', frm(false), createGruntProxy({ confirm: async () => true }), { field: 'app_name', value: 'X', oldValue: 'Y' })
    expect(request).not.toHaveBeenCalled()
  })
})
