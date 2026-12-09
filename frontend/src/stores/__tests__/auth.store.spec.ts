import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { reloadAt, useAuthStore } from '@/stores/auth'
import { accessToken } from '@/core/accessToken'

// Mocks

const { mockPost, mockGet, mockPatch } = vi.hoisted(() => ({
  mockPost: vi.fn(),
  mockGet: vi.fn(),
  mockPatch: vi.fn(),
}))

vi.mock('@/core/api/client', () => ({
  default: {
    post: mockPost,
    get: mockGet,
    patch: mockPatch,
    // call() sends everything through request(): route it to the verb mocks
    request: ({ url, method, params, data }: { url: string; method: string; params?: object; data?: object }) => {
      const extra = method === 'GET' ? params : data
      const rest = extra && Object.keys(extra).length ? [method === 'GET' ? { params } : extra] : []
      return (method === 'GET' ? mockGet : mockPost)(url, ...rest)
    },
    interceptors: {
      request: { use: vi.fn() },
      response: { use: vi.fn() },
    },
  },
}))

vi.mock('@/core/composables/useColorMode', () => ({
  useColorMode: () => ({ setTheme: vi.fn() }),
}))

// Fixtures

const fakeUser = {
  id: 'usr-1',
  email: 'admin@grunt.local',
  full_name: 'Admin',
  roles: ['System Manager'],
  theme: 'system' as const,
}

const fakeTokenResponse = {
  access_token: 'fake-access-token',
  token_type: 'bearer',
  user: fakeUser,
}

/** Wrap a payload in the standard {success, data} envelope, as the real API returns. */
function envelope<T>(data: T) {
  return { success: true, data }
}

function jwt(expInSeconds: number): string {
  const exp = Math.floor(Date.now() / 1000) + expInSeconds
  return `h.${btoa(JSON.stringify({ exp }))}.s`
}

const REFRESH = '/api/v1/method/grunt.auth.user_api.refresh_api'

// Tests

describe('useAuthStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    accessToken.value = null
    localStorage.clear()
    sessionStorage.clear()
    mockPost.mockReset()
    mockGet.mockReset()
    mockPatch.mockReset()
  })

  describe('initial state', () => {
    it('is not logged in by default', () => {
      const auth = useAuthStore()
      expect(auth.isLoggedIn).toBe(false)
    })
  })

  describe('restore', () => {
    it('turns the session cookie into an access token and a profile', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope(fakeTokenResponse) })
      const auth = useAuthStore()
      await auth.restore()
      expect(mockPost).toHaveBeenCalledWith(REFRESH)
      expect(auth.token).toBe('fake-access-token')
      expect(auth.user?.email).toBe('admin@grunt.local')
    })

    it('stays signed out without a session', async () => {
      mockPost.mockRejectedValueOnce({ response: { status: 401 } })
      const auth = useAuthStore()
      await auth.restore()
      expect(auth.isLoggedIn).toBe(false)
      expect(mockGet).not.toHaveBeenCalled()
    })

    it('offline, signs in with the cached profile', async () => {
      mockPost.mockRejectedValueOnce({ request: {} }) // no response: network down
      mockGet.mockResolvedValueOnce({ data: envelope(fakeUser) })
      const auth = useAuthStore()
      await auth.restore()
      expect(auth.token).toBeNull()
      expect(auth.user?.email).toBe('admin@grunt.local')
      expect(auth.isLoggedIn).toBe(true)
    })

    it("resumes this tab's impersonation", async () => {
      const token = jwt(600)
      sessionStorage.setItem('grunt_impersonation', JSON.stringify({
        token,
        by: { email: 'boss@grunt.local', full_name: 'Boss' },
      }))
      mockGet.mockResolvedValueOnce({ data: envelope({ ...fakeUser, email: 'member@grunt.local' }) })
      const auth = useAuthStore()
      await auth.restore()
      expect(mockPost).not.toHaveBeenCalled()
      expect(auth.token).toBe(token)
      expect(auth.isImpersonating).toBe(true)
      expect(auth.user?.email).toBe('member@grunt.local')
    })
  })

  describe('impersonation', () => {
    const START = '/api/v1/method/grunt.auth.user_api.start_impersonation_api'
    const STOP = '/api/v1/method/grunt.auth.user_api.stop_impersonation_api'

    function mockSessions() {
      mockPost.mockImplementation((url: string) => {
        if (url === START) {
          return Promise.resolve({ data: envelope({
            access_token: jwt(600),
            user: { ...fakeUser, email: 'member@grunt.local' },
            impersonated_by: { id: 'usr-1', email: 'boss@grunt.local', full_name: 'Boss' },
          }) })
        }
        if (url === STOP) return Promise.resolve({ data: { success: true } })
        return Promise.resolve({ data: envelope(fakeTokenResponse) })
      })
    }

    it('returns to the page the impersonation started from', async () => {
      mockSessions()
      const auth = useAuthStore()
      await auth.startImpersonation('usr-2', '/app/grunt/User/usr-2?tab=roles')
      expect(JSON.parse(sessionStorage.getItem('grunt_impersonation')!).from)
        .toBe('/app/grunt/User/usr-2?tab=roles')
      expect(await auth.stopImpersonation()).toBe('/app/grunt/User/usr-2?tab=roles')
      expect(auth.isImpersonating).toBe(false)
      expect(sessionStorage.getItem('grunt_impersonation')).toBeNull()
    })

    it('keeps the return page across a reload of the tab', async () => {
      sessionStorage.setItem('grunt_impersonation', JSON.stringify({
        token: jwt(600),
        by: { email: 'boss@grunt.local', full_name: 'Boss' },
        from: '/app/grunt/User/usr-2',
      }))
      mockGet.mockResolvedValueOnce({ data: envelope(fakeUser) })
      mockSessions()
      const auth = useAuthStore()
      await auth.restore()
      expect(await auth.stopImpersonation()).toBe('/app/grunt/User/usr-2')
    })

    it('ignores a return page that is not a local path', async () => {
      mockSessions()
      const auth = useAuthStore()
      await auth.startImpersonation('usr-2', '//evil.example/x')
      expect(await auth.stopImpersonation()).toBeNull()
    })

    it.each([
      String.raw`/\evil.example/x`,
      '/\t/evil.example/x',
      '/\n/evil.example',
      // dot segments normalise it to `//pivot.example//evil.example/x`
      '/.//pivot.example//evil.example/x',
    ])(
      'ignores a return page the URL parser takes off the origin: %j',
      async (from) => {
        mockSessions()
        const auth = useAuthStore()
        await auth.startImpersonation('usr-2', from)
        expect(await auth.stopImpersonation()).toBeNull()
      },
    )
  })

  describe('reloadAt', () => {
    let reload: ReturnType<typeof vi.fn>
    beforeEach(() => {
      history.replaceState(null, '', '/app/grunt/User/usr-2')
      reload = vi.fn()
      vi.spyOn(window, 'location', 'get').mockReturnValue({
        ...window.location, pathname: window.location.pathname, search: '', origin: window.location.origin, reload,
      } as Location)
    })
    afterEach(() => { vi.restoreAllMocks() })

    it('reloads the page when only the fragment differs', () => {
      reloadAt('/app/grunt/User/usr-2#roles')
      expect(reload).toHaveBeenCalledTimes(1)
      expect(history.state).toBeNull()
    })

    it('navigates to another page', () => {
      const loc = window.location
      reloadAt('/app/grunt/User/usr-3')
      expect(reload).not.toHaveBeenCalled()
      expect(loc.href).toBe('/app/grunt/User/usr-3')
    })

    it('goes home instead of a path that would leave the origin', () => {
      const loc = window.location
      reloadAt('/.//pivot.example//evil.example/x')
      expect(loc.href).toBe('/')
    })
  })

  describe('login', () => {
    it('sets token and user on success', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope(fakeTokenResponse) })
      const auth = useAuthStore()
      await auth.login('admin@grunt.local', 'password')
      expect(auth.isLoggedIn).toBe(true)
      expect(auth.token).toBe('fake-access-token')
      expect(auth.user?.email).toBe('admin@grunt.local')
    })

    it('keeps no token in storage', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope(fakeTokenResponse) })
      const auth = useAuthStore()
      await auth.login('admin@grunt.local', 'password')
      expect(localStorage.length).toBe(0)
      expect(sessionStorage.length).toBe(0)
    })

    it('posts the credentials', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope(fakeTokenResponse) })
      const auth = useAuthStore()
      await auth.login('user@test.com', 'pass123')
      expect(mockPost).toHaveBeenCalledWith(
        '/api/v1/method/grunt.auth.user_api.login_api',
        { email: 'user@test.com', password: 'pass123' },
      )
    })

    it('throws on invalid credentials', async () => {
      mockPost.mockRejectedValueOnce({ response: { status: 401 } })
      const auth = useAuthStore()
      await expect(auth.login('bad@email.com', 'wrong')).rejects.toBeTruthy()
      expect(auth.isLoggedIn).toBe(false)
    })
  })

  describe('logout', () => {
    it('clears state', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope(fakeTokenResponse) })
      const auth = useAuthStore()
      await auth.login('admin@grunt.local', 'password')
      mockPost.mockResolvedValueOnce({ data: { success: true } }) // logout endpoint
      await auth.logout()
      expect(auth.isLoggedIn).toBe(false)
      expect(auth.token).toBeNull()
      expect(auth.user).toBeNull()
    })

    it('clears state even if logout API fails', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope(fakeTokenResponse) })
      const auth = useAuthStore()
      await auth.login('admin@grunt.local', 'password')
      mockPost.mockRejectedValueOnce(new Error('Network error'))
      await auth.logout()
      expect(auth.isLoggedIn).toBe(false)
    })
  })

  describe('refresh', () => {
    it('returns true and updates the token on success', async () => {
      mockPost.mockResolvedValueOnce({ data: envelope({ ...fakeTokenResponse, access_token: 'new-access' }) })
      const auth = useAuthStore()
      const ok = await auth.refresh()
      expect(ok).toBe(true)
      expect(mockPost).toHaveBeenCalledWith(REFRESH)
      expect(auth.token).toBe('new-access')
    })

    it('returns false and logs out on 401 response', async () => {
      accessToken.value = jwt(-60)
      mockPost.mockRejectedValueOnce({ response: { status: 401 } })
      const auth = useAuthStore()
      const ok = await auth.refresh()
      expect(ok).toBe(false)
      expect(auth.token).toBeNull()
    })

    it('keeps the session on a network error', async () => {
      const stale = jwt(-60)
      accessToken.value = stale
      mockPost.mockRejectedValueOnce({ request: {} })
      const auth = useAuthStore()
      expect(await auth.refresh()).toBe(false)
      expect(auth.token).toBe(stale)
    })

    it('does not renew an impersonation token', async () => {
      sessionStorage.setItem('grunt_impersonation', JSON.stringify({
        token: jwt(600),
        by: { email: 'boss@grunt.local', full_name: 'Boss' },
      }))
      mockGet.mockResolvedValueOnce({ data: envelope(fakeUser) })
      const auth = useAuthStore()
      await auth.restore()
      expect(await auth.refresh()).toBe(false)
      expect(mockPost).not.toHaveBeenCalled()
    })
  })

  describe('fetchMe', () => {
    it('populates user on success', async () => {
      accessToken.value = 'valid-token'
      mockGet.mockResolvedValueOnce({ data: envelope(fakeUser) })
      const auth = useAuthStore()
      await auth.fetchMe()
      expect(auth.user?.email).toBe('admin@grunt.local')
    })

    it('logs out on 401', async () => {
      accessToken.value = 'bad-token'
      mockGet.mockRejectedValueOnce({ response: { status: 401 } })
      const auth = useAuthStore()
      await auth.fetchMe()
      expect(auth.isLoggedIn).toBe(false)
    })
  })
})
