import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

const { client, loadModule } = vi.hoisted(() => ({
  client: { get: vi.fn(), post: vi.fn(), request: vi.fn() },
  loadModule: vi.fn(),
}))
vi.mock('@/core/api/client', () => ({ default: client, refreshSession: vi.fn() }))
vi.mock('@/core/captchaModule', () => ({ loadCaptchaModule: loadModule }))
vi.mock('@/core/composables/useSiteConfig', async () => {
  const { ref } = await import('vue')
  return { useSiteConfig: () => ({ allowRegistration: ref(true), passwordLogin: ref(true), config: ref({}), appName: ref('G'), appLogo: ref('') }) }
})

import i18n from '@/plugins/i18n'
import ForgotPassword from '../ForgotPassword.vue'
import Login from '../Login.vue'

type Req = { url: string; data?: Record<string, unknown>; params?: { place?: string }; headers?: Record<string, string> }
const refuse = (status: number, code: string) => ({ response: { status, data: { error: { code, message: code } } } })
const LOGIN = 'user_api.login_api'
const REGISTER = 'user_api.register_full_name_api'

let required: Record<string, boolean>
let answer: Record<string, (r: Req) => unknown>
let requests: Req[]
let mountedPlaces: string[]
let w: VueWrapper | undefined

const of = (part: string) => requests.filter((r) => r.url.includes(part))

async function open(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: ['/login', '/signup', '/forgot-password', '/:p(.*)*'].map((p) => ({ path: p, component: { template: '<i/>' } })),
  })
  router.push(path)
  await router.isReady()
  w = mount(path === '/forgot-password' ? ForgotPassword : Login, {
    global: { plugins: [i18n, router], stubs: { AppBrand: true } },
  })
  await flushPromises()
  return w
}

const fill = async (values: Record<string, string>) => {
  for (const [id, value] of Object.entries(values)) await w!.find(`#${id}`).setValue(value)
}
const submit = async () => {
  await w!.find('form').trigger('submit')
  await flushPromises()
}
const value = (id: string) => (w!.find(`#${id}`).element as HTMLInputElement).value

beforeEach(() => {
  setActivePinia(createPinia())
  required = {}
  answer = {}
  requests = []
  mountedPlaces = []
  let n = 0
  loadModule.mockResolvedValue({
    mount: async (_el: HTMLElement, options: { at: string }) => {
      mountedPlaces.push(options.at)
      return { token: async () => `tok${++n}`, reset: () => {}, destroy: () => {} }
    },
  })
  client.get.mockResolvedValue({ data: { data: [{ name: 'email', label: 'Email', kind: 'challenge' }] } })
  const handle = async (r: Req) => {
    requests.push(r)
    if (r.url.includes('captcha.api.get_widget')) {
      const place = r.params!.place!
      return { data: { data: { place, provider: 'f', module: '/m.js', options: { at: place }, required: !!required[place] } } }
    }
    const key = Object.keys(answer).find((k) => r.url.includes(k))
    if (!key) throw refuse(500, 'UNEXPECTED')
    return { data: { data: answer[key](r) } }
  }
  client.request.mockImplementation(handle)
  client.post.mockImplementation((url: string, data: Record<string, unknown>, config?: { headers?: Record<string, string> }) =>
    handle({ url, data, headers: config?.headers }))
})
afterEach(() => w?.unmount())

const needsToken = (r: Req) => {
  if (!r.headers?.['X-Captcha-Token']) throw refuse(403, 'CAPTCHA_REQUIRED')
}

describe('CAPTCHA on the sign-in pages', () => {
  it('appears when asked for and keeps what was typed', async () => {
    answer[LOGIN] = (r) => { needsToken(r); throw refuse(401, 'UNAUTHORIZED') }
    await open('/login')
    expect(mountedPlaces).toEqual([])
    await fill({ email: 'ivan@x.ua', password: 'pass1234' })
    await submit()
    expect(mountedPlaces).toEqual(['login'])
    expect([value('email'), value('password')]).toEqual(['ivan@x.ua', 'pass1234'])
    await submit()
    expect(of(LOGIN)[1].headers).toEqual({ 'X-Captcha-Token': 'tok1' })
  })

  it('swaps the widget with the form', async () => {
    required = { login: true, registration: true }
    await open('/login')
    expect(mountedPlaces).toEqual(['login'])
    await w!.vm.$router.replace('/signup')
    await flushPromises()
    expect(mountedPlaces).toEqual(['login', 'registration'])
    expect(w!.findAll('[data-captcha-place]').map((e) => e.attributes('data-captcha-place'))).toEqual(['registration'])
  })

  it('asks again at sign-in after a registration, without registering twice', async () => {
    required = { registration: true }
    answer[REGISTER] = (r) => { needsToken(r); return { approval_pending: false } }
    answer[LOGIN] = (r) => { needsToken(r); throw refuse(401, 'UNAUTHORIZED') }
    await open('/signup')
    await fill({ 'full-name': 'Ivan I', email: 'ivan@x.ua', password: 'pass1234', 'password-confirm': 'pass1234' })
    await submit()
    expect(w!.vm.$route.path).toBe('/login')
    expect([value('email'), value('password')]).toEqual(['ivan@x.ua', 'pass1234'])
    expect(w!.find('[data-captcha-place=login]').exists()).toBe(true)
    await submit()
    expect(of(REGISTER)).toHaveLength(1)
    expect(of(LOGIN)).toHaveLength(2)
  })

  it('shows the sign-in widget at once when it is known to be needed', async () => {
    required = { login: true, registration: true }
    answer[REGISTER] = (r) => { needsToken(r); return { approval_pending: false } }
    await open('/login')
    await w!.vm.$router.replace('/signup')
    await flushPromises()
    await fill({ 'full-name': 'Ivan I', email: 'ivan@x.ua', password: 'pass1234', 'password-confirm': 'pass1234' })
    await submit()
    expect(w!.vm.$route.path).toBe('/login')
    expect(w!.find('[data-captcha-place=login]').exists()).toBe(true)
    expect(w!.text()).toContain(i18n.global.t('Confirm that you are not a robot and try again'))
    expect(of(LOGIN)).toHaveLength(0)
  })

  it('takes a new token for each emailed code', async () => {
    answer['auth/email/begin'] = (r) => { needsToken(r); return { challenge_token: 'c' } }
    await open('/login')
    await fill({ email: 'ivan@x.ua' })
    const click = async (text: string) => {
      await w!.findAll('button').find((b) => b.text() === text)!.trigger('click')
      await flushPromises()
    }
    const t = i18n.global.t
    await click(t('Email me a code'))
    expect(mountedPlaces).toEqual(['email_code'])
    await click(t('Email me a code'))
    await click(t('Resend'))
    const tokens = of('auth/email/begin').slice(1).map((r) => r.headers!['X-Captcha-Token'])
    expect(new Set(tokens).size).toBe(2)
  })

  it('guards password recovery', async () => {
    required = { password_recovery: true }
    answer['forgot_password_api'] = (r) => { needsToken(r); return true }
    await open('/forgot-password')
    await fill({ 'forgot-email': 'ivan@x.ua' })
    await submit()
    expect(of('forgot_password_api')).toHaveLength(1)
    expect(w!.find('form').exists()).toBe(false)
  })
})

describe('a visitor faster than the widget', () => {
  it('waits for it instead of turning the visitor back', async () => {
    required = { registration: true }
    answer = { [REGISTER]: (r) => (needsToken(r), {}), [LOGIN]: () => ({}) }
    let ready!: () => void
    const module = await loadModule()
    loadModule.mockReturnValue(new Promise((resolve) => { ready = () => resolve(module) }))
    await open('/signup')
    await fill({ 'full-name': 'N', email: 'a@x.ua', password: 'S3cret-pass', 'password-confirm': 'S3cret-pass' })
    await submit()
    expect(of(REGISTER)).toHaveLength(0)
    expect(w!.text()).not.toContain('not a robot')
    ready()
    await flushPromises()
    expect(of(REGISTER)[0].headers).toMatchObject({ 'X-Captcha-Token': 'tok1' })
  })

  it('waits to hear whether the place asks at all', async () => {
    required = { registration: true }
    answer = { [REGISTER]: (r) => (needsToken(r), {}), [LOGIN]: () => ({}) }
    const handle = client.request.getMockImplementation()!
    let ready!: () => void
    const gate = new Promise<void>((resolve) => { ready = resolve })
    client.request.mockImplementation(async (r: Req) => {
      if (r.url.includes('get_widget')) await gate
      return handle(r)
    })
    await open('/signup')
    await fill({ 'full-name': 'N', email: 'a@x.ua', password: 'S3cret-pass', 'password-confirm': 'S3cret-pass' })
    await submit()
    ready()
    await flushPromises()
    await flushPromises()
    expect(of(REGISTER)).toHaveLength(1)
    expect(of(REGISTER)[0].headers).toMatchObject({ 'X-Captcha-Token': 'tok1' })
  })
})
