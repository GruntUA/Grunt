import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'

const { mockCall, loadModule } = vi.hoisted(() => ({ mockCall: vi.fn(), loadModule: vi.fn() }))
vi.mock('@/core/api/call', async (original) => ({
  ...(await original<typeof import('@/core/api/call')>()),
  call: mockCall,
}))
vi.mock('@/core/captchaModule', () => ({ loadCaptchaModule: loadModule }))

import { ApiError } from '@/core/api/call'
import { useCaptcha, type Captcha } from '@/core/captcha'
import i18n from '@/plugins/i18n'
import CaptchaWidget from '../CaptchaWidget.vue'

const info = (required: boolean) => ({ place: 'login', provider: 'fake', module: '/m.js', options: { key: 'k' }, required })
const widget = { token: vi.fn(), reset: vi.fn(), destroy: vi.fn() }
const providerMount = vi.fn()
const asks = () => new ApiError('Confirm', 403, 'CAPTCHA_REQUIRED')

let w: VueWrapper | undefined
let captcha: Captcha

async function open(answer: unknown) {
  mockCall.mockResolvedValue(answer)
  w = mount(
    defineComponent({
      setup() {
        captcha = useCaptcha('login')
        return () => h(CaptchaWidget, { captcha })
      },
    }),
    { global: { plugins: [i18n] } },
  )
  await captcha.prepare()
  await flushPromises()
}

beforeEach(() => {
  vi.resetAllMocks()
  widget.token.mockResolvedValue('tok')
  providerMount.mockResolvedValue(widget)
  loadModule.mockResolvedValue({ mount: providerMount })
})
afterEach(() => w?.unmount())

describe('CaptchaWidget', () => {
  it('is absent when the site asks for nothing', async () => {
    await open(null)
    const action = vi.fn().mockResolvedValue('done')
    expect(await captcha.run(action)).toBe('done')
    expect(action).toHaveBeenCalledWith({})
    expect(loadModule).not.toHaveBeenCalled()
  })

  it('mounts the provider with its options and the language', async () => {
    await open(info(true))
    expect(providerMount).toHaveBeenCalledWith(expect.any(HTMLElement), { key: 'k', lang: i18n.global.locale.value })
  })

  it('waits for CAPTCHA_REQUIRED when not required up front', async () => {
    await open(info(false))
    expect(captcha.visible.value).toBe(false)
    await expect(captcha.run(() => Promise.reject(asks()))).rejects.toMatchObject({ code: 'CAPTCHA_REQUIRED' })
    await flushPromises()
    expect(captcha.visible.value).toBe(true)
    expect(providerMount).toHaveBeenCalled()
  })

  it('understands a raw axios error', async () => {
    await open(info(false))
    const raw = { response: { status: 403, data: { error: { code: 'CAPTCHA_REQUIRED', message: 'x' } } } }
    await expect(captcha.run(() => Promise.reject(raw))).rejects.toBe(raw)
    expect(captcha.visible.value).toBe(true)
  })

  it('sends the token and resets after a failure and after a success', async () => {
    await open(info(true))
    const action = vi.fn().mockRejectedValueOnce(new ApiError('no', 401, 'UNAUTHORIZED')).mockResolvedValue('in')
    await expect(captcha.run(action)).rejects.toMatchObject({ status: 401 })
    expect(action).toHaveBeenCalledWith({ 'X-Captcha-Token': 'tok' })
    expect(widget.reset).toHaveBeenCalledTimes(1)
    await captcha.run(action)
    expect(widget.reset).toHaveBeenCalledTimes(2)
  })

  it('does not call the server before the visitor is done', async () => {
    await open(info(true))
    widget.token.mockResolvedValue(null)
    const action = vi.fn()
    await expect(captcha.run(action)).rejects.toMatchObject({ code: 'CAPTCHA_REQUIRED' })
    expect(action).not.toHaveBeenCalled()
  })

  it('says so when the module cannot load, and lets the server decide', async () => {
    loadModule.mockRejectedValue(new Error('blocked'))
    await open(info(true))
    expect(w!.text()).toContain('could not be loaded')
    const action = vi.fn().mockResolvedValue('in')
    await captcha.run(action)
    expect(action).toHaveBeenCalledWith({ 'X-Captcha-Token': 'unavailable' })
  })

  it.each([['the server has no module', { ...info(true), module: null }]])('is failed when %s', async (_n, answer) => {
    await open(answer)
    expect(w!.text()).toContain('could not be loaded')
    expect(loadModule).not.toHaveBeenCalled()
  })

  it('is failed when a CAPTCHA is required but its description will not load', async () => {
    await open(null)
    mockCall.mockRejectedValue(new Error('down'))
    await expect(captcha.run(() => Promise.reject(asks()))).rejects.toMatchObject({ code: 'CAPTCHA_REQUIRED' })
    await flushPromises()
    expect(w!.text()).toContain('could not be loaded')
    const action = vi.fn().mockResolvedValue('in')
    await captcha.run(action)
    expect(action).toHaveBeenCalledWith({ 'X-Captcha-Token': 'unavailable' })
  })

  it('gives up on a module that stalls, and drops it if it comes late', async () => {
    vi.useFakeTimers()
    try {
      let arrive: (m: unknown) => void = () => {}
      loadModule.mockReturnValue(new Promise((resolve) => { arrive = resolve }))
      await open(info(true))
      await vi.advanceTimersByTimeAsync(15_000)
      expect(w!.text()).toContain('could not be loaded')
      arrive({ mount: providerMount })
      await vi.advanceTimersByTimeAsync(0)
      expect(captcha.handle.value).toBe('failed')
      expect(widget.destroy).toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('leaves a widget that replaced the used one alone', async () => {
    await open(info(true))
    const next = { token: vi.fn(), reset: vi.fn(), destroy: vi.fn() }
    await captcha.run(async () => { captcha.handle.value = next })
    expect(next.reset).not.toHaveBeenCalled()
    expect(widget.reset).not.toHaveBeenCalled()
  })

  it('destroys the provider widget on unmount', async () => {
    await open(info(true))
    w!.unmount()
    w = undefined
    expect(widget.destroy).toHaveBeenCalled()
  })
})
