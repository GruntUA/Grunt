/**
 * CAPTCHA in front of an action of a page (grunt.captcha).
 *
 * `prepare()` asks the server whether the place wants one up front; `run()`
 * adds the token to the action's headers. Where it is wanted only after
 * failures, the server answers `CAPTCHA_REQUIRED` and `run()` shows the widget
 * for the next try. `CaptchaWidget.vue` draws it.
 */
import { ref, shallowRef, watch, type Ref, type ShallowRef } from 'vue'
import { ApiError, call, toApiError } from '@/core/api/call'
import type { CaptchaHandle } from '@/core/captchaModule'
import i18n from '@/plugins/i18n'

export interface CaptchaInfo {
  place: string
  provider: string | null
  /** `null` - the provider or its settings are broken. */
  module: string | null
  options: Record<string, unknown>
  required: boolean
}

export interface Captcha {
  place: string
  visible: Ref<boolean>
  widget: Ref<CaptchaInfo | null>
  /** The mounted provider widget; `null` while it loads, `'failed'` when it could not. */
  handle: ShallowRef<CaptchaHandle | 'failed' | null>
  prepare(): Promise<void>
  run<T>(action: (headers: Record<string, string>) => Promise<T>): Promise<T>
}

const HEADER = 'X-Captcha-Token'
// The provider's script did not load. No proof of anything: the server asks the
// provider itself, and lets a sign-in through only if it really is down.
const UNAVAILABLE = 'unavailable'
// CaptchaWidget gives up on a stalled provider earlier; this only ends the wait
// when the page took the widget away.
const MOUNT_TIMEOUT = 15_000

export function useCaptcha(place: string): Captcha {
  const visible = ref(false)
  const widget = ref<CaptchaInfo | null>(null)
  const handle = shallowRef<CaptchaHandle | 'failed' | null>(null)

  async function load(): Promise<void> {
    try {
      widget.value = (await call('grunt.captcha.api.get_widget', { place })) as CaptchaInfo | null
    } catch {
      // The action itself will say whether a CAPTCHA is needed.
    }
  }

  let preparing: Promise<void> | undefined
  function prepare(): Promise<void> {
    preparing = (async () => {
      if (!widget.value) await load()
      if (widget.value?.required) visible.value = true
    })()
    return preparing
  }

  /** The widget once it is there: a filled-in form may be sent before it loads. */
  function mounted(): Promise<CaptchaHandle | 'failed' | null> {
    if (handle.value) return Promise.resolve(handle.value)
    return new Promise((resolve) => {
      const done = (value: CaptchaHandle | 'failed' | null) => {
        clearTimeout(timer)
        stop()
        resolve(value)
      }
      const timer = setTimeout(() => done(null), MOUNT_TIMEOUT)
      const stop = watch(handle, (value) => { if (value) done(value) }, { flush: 'sync' })
    })
  }

  async function token(current: CaptchaHandle | 'failed' | null): Promise<string> {
    if (current === 'failed') return UNAVAILABLE
    const value = await current?.token()
    if (value) return value
    throw new ApiError(
      i18n.global.t('Confirm that you are not a robot and try again'),
      403,
      'CAPTCHA_REQUIRED',
    )
  }

  async function run<T>(action: (headers: Record<string, string>) => Promise<T>): Promise<T> {
    await preparing
    const used = visible.value ? await mounted() : undefined
    const headers: Record<string, string> = used === undefined ? {} : { [HEADER]: await token(used) }
    try {
      return await action(headers)
    } catch (err) {
      if (toApiError(err).code === 'CAPTCHA_REQUIRED') {
        if (!widget.value) await load()
        // Required, yet nothing describes it: shown as failed, so the next try
        // asks the server to judge the provider instead of repeating this one.
        widget.value ??= { place, provider: null, module: null, options: {}, required: true }
        visible.value = true
      }
      throw err
    } finally {
      // A token serves one attempt, whatever came of it. Meanwhile the page may
      // have replaced the widget: the new one has a challenge of its own.
      if (used && used !== 'failed' && used === handle.value) used.reset()
    }
  }

  return { place, visible, widget, handle, prepare, run }
}
