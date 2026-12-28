import { beforeEach, describe, expect, it, vi } from 'vitest'

// The script of server-rendered pages: public/js/captcha.js, served as is.
// @ts-expect-error -- plain JavaScript, no types
import { setup } from '../../../../public/js/captcha.js'

const token = vi.fn<() => Promise<string | null>>()
const mounted = vi.fn()
const reset = vi.fn()

const load = async () => ({
  mount: async (el: HTMLElement, options: unknown) => {
    mounted(el, options)
    return { token, reset, destroy: () => {} }
  },
})

function page(required = true) {
  const data = { required, module: '/m.js', options: { key: 'k' }, lang: 'uk', texts: { failed: 'Not loaded', required: 'Confirm' } }
  document.body.innerHTML = `<form><div data-captcha='${JSON.stringify(data)}'>
    <div data-captcha-widget></div><p data-captcha-message hidden></p>
    <input type="hidden" name="captcha_token"></div>
    <button name="act" value="send">Go</button></form>`
  const form = document.querySelector('form')!
  const sent = vi.fn((e: Event) => e.preventDefault())
  return { form, sent, root: document.querySelector<HTMLElement>('[data-captcha]')! }
}

const field = () => document.querySelector<HTMLInputElement>('[name=captcha_token]')!
const message = () => document.querySelector<HTMLElement>('[data-captcha-message]')!
const click = () => document.querySelector('button')!.click()

describe('captcha on a server-rendered page', () => {
  beforeEach(() => { token.mockReset(); mounted.mockReset(); reset.mockReset() })

  it('mounts the module with its options and the language', async () => {
    const { root } = page()
    await setup(root, load)
    expect(mounted).toHaveBeenCalledWith(expect.any(HTMLElement), { key: 'k', lang: 'uk' })
  })

  it('holds the form, fills the field and submits once with the pressed button', async () => {
    const { form, sent, root } = page()
    token.mockResolvedValue('tok')
    await setup(root, load)
    form.addEventListener('submit', (e) => { if (!e.defaultPrevented) sent(e) })
    click()
    click()
    await vi.waitFor(() => expect(sent).toHaveBeenCalled())
    expect(sent).toHaveBeenCalledTimes(1)
    expect(field().value).toBe('tok')
    expect((sent.mock.calls[0][0] as SubmitEvent).submitter?.getAttribute('value')).toBe('send')
  })

  // A browser runs microtasks while it still dispatches the first submit, and
  // ignores a requestSubmit() made then. jsdom does not, so check the timing.
  it('submits only after the first submit event is over', async () => {
    const { form, root } = page()
    token.mockResolvedValue('tok')
    await setup(root, load)
    const again = vi.spyOn(form, 'requestSubmit').mockImplementation(() => {})
    click()
    for (let i = 0; i < 20; i++) await Promise.resolve()
    expect(again).not.toHaveBeenCalled()
    await vi.waitFor(() => expect(again).toHaveBeenCalledTimes(1))
  })

  it('does not submit without a token and says why', async () => {
    const { form, sent, root } = page()
    token.mockResolvedValue(null)
    await setup(root, load)
    form.addEventListener('submit', (e) => { if (!e.defaultPrevented) sent(e) })
    click()
    await vi.waitFor(() => expect(message().hidden).toBe(false))
    expect(message().textContent).toBe('Confirm')
    expect(sent).not.toHaveBeenCalled()
  })

  it('gives up on a module that stalls', async () => {
    vi.useFakeTimers()
    try {
      const { root } = page()
      const done = setup(root, () => new Promise(() => {}))
      await vi.advanceTimersByTimeAsync(15_000)
      await done
      expect(message().textContent).toBe('Not loaded')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps the held submit from the other handlers of the page', async () => {
    const { form, root } = page()
    token.mockResolvedValue(null)
    await setup(root, load)
    const other = vi.fn()
    form.addEventListener('submit', other)
    click()
    await vi.waitFor(() => expect(message().hidden).toBe(false))
    expect(other).not.toHaveBeenCalled()
  })

  it('says so when the module cannot be loaded', async () => {
    const { form, sent, root } = page()
    await setup(root, async () => { throw new Error('blocked') })
    form.addEventListener('submit', (e) => { if (!e.defaultPrevented) sent(e) })
    expect(message().textContent).toBe('Not loaded')
    click()
    await Promise.resolve()
    expect(sent).not.toHaveBeenCalled()
  })

  it.each([
    ['is not solved', load],
    ['cannot be loaded', async () => { throw new Error('blocked') }],
  ])('sends the form without a token when the widget is optional and %s', async (_name, module) => {
    const { form, sent, root } = page(false)
    token.mockResolvedValue(null)
    await setup(root, module)
    form.addEventListener('submit', (e) => { if (!e.defaultPrevented) sent(e) })
    click()
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1))
    expect(field().value).toBe('')
  })

  it('does not wait for an optional widget that is still loading', async () => {
    const { form, sent, root } = page(false)
    void setup(root, () => new Promise(() => {}))
    form.addEventListener('submit', (e) => { if (!e.defaultPrevented) sent(e) })
    click()
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1))
  })
})
