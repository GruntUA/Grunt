/** What a provider's widget offers the page. `token` is `null` until the visitor is done. */
export interface CaptchaHandle {
  token(): Promise<string | null>
  reset(): void
  destroy(): void
}

/** A provider's browser module, served by its app (grunt/captcha/base.py). */
export interface CaptchaModule {
  mount(element: HTMLElement, options: Record<string, unknown> & { lang: string }): Promise<CaptchaHandle>
}

export function loadCaptchaModule(url: string): Promise<CaptchaModule> {
  return import(/* @vite-ignore */ url)
}
