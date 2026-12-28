/**
 * CAPTCHA on server-rendered pages (grunt/captcha/website.py).
 *
 * Mounts the site's provider - a module exporting `mount(element, options)` that
 * resolves to `{ token(), reset(), destroy() }` - and holds the form until its
 * token is in the hidden field. Where the CAPTCHA comes only after failures
 * (`required` is off) the form goes without one too: the server decides.
 */
const load = (url) => {
  if (!url) throw new Error('the provider is not available')
  return import(url)
}
const LOAD_TIMEOUT = 12_000 // a blocked host may neither answer nor refuse
const stalled = () =>
  new Promise((_resolve, reject) => setTimeout(() => reject(new Error('timed out')), LOAD_TIMEOUT))

export async function setup(root, loadModule = load) {
  const { module, options, lang, texts, required } = JSON.parse(root.dataset.captcha)
  const form = root.closest('form')
  const field = root.querySelector('input[type=hidden]')
  const message = root.querySelector('[data-captcha-message]')
  const say = (text) => {
    message.textContent = text
    message.hidden = !text
  }

  const solved = async () => {
    try {
      // Optional: not worth holding the form for a widget still loading.
      return await (required ? await mounting : widget)?.token()
    } catch {
      return null
    }
  }

  let widget = null
  let failed = false
  let busy = false
  let ready = false // the token is in the field: let this submit through

  form?.addEventListener('submit', async (event) => {
    if (ready) {
      ready = false
      return
    }
    event.preventDefault()
    // Not a submit yet for the page's own handlers ("Sending…").
    event.stopImmediatePropagation()
    if (busy || (failed && required)) return
    busy = true
    try {
      const token = await solved()
      if (!token && required) {
        if (!failed) say(texts.required)
        return
      }
      say('')
      field.value = token || ''
      // Past the dispatch of this event: until then a browser ignores requestSubmit().
      await new Promise((resolve) => setTimeout(resolve))
      ready = true
      form.requestSubmit(event.submitter)
      ready = false
    } finally {
      busy = false
    }
  }, { capture: true })

  // Back from the next page: the token in the form is spent.
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) widget?.reset()
  })

  const mount = async () => {
    const provider = await loadModule(module)
    const mounted = await provider.mount(root.querySelector('[data-captcha-widget]'), { ...options, lang })
    if (failed) mounted.destroy()
    return mounted
  }
  const mounting = Promise.race([mount(), stalled()])
    .then((mounted) => (widget = mounted))
    .catch(() => {
      failed = true
      say(texts.failed)
      return null
    })
  await mounting
}

for (const root of document.querySelectorAll('[data-captcha]')) setup(root)
