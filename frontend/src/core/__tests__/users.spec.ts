import { beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

const usersDisplay = vi.fn()
vi.mock('@/core/api/auth-admin', () => ({ authApi: { usersDisplay: (ids: string[]) => usersDisplay(ids) } }))

import {
  _resetUsers, ensureUsers, primeUsers, resolveUserNames, userAvatar, userInitials, userName,
} from '@/core/users'

const flush = () => new Promise((r) => setTimeout(r, 0))

describe('user directory (#357)', () => {
  beforeEach(() => {
    _resetUsers()
    usersDisplay.mockReset()
    usersDisplay.mockImplementation(async (ids: string[]) =>
      Object.fromEntries(ids.map((id) => [id, { id, name: `Name ${id}`, avatar: id === 'a1' ? '/a.png' : null }])))
  })

  it('shows the id until the name arrives, then the name', async () => {
    expect(userName('a1')).toBe('a1')
    await flush()
    expect(userName('a1')).toBe('Name a1')
    expect(userAvatar('a1')).toBe('/a.png')
    expect(userInitials('a1')).toBe('NA')
  })

  it('asks for every id of a tick in one request, and only once', async () => {
    userName('a1')
    userName('b2')
    userName('a1')
    await nextTick()
    await flush()
    await ensureUsers(['a1', 'b2'])
    expect(usersDisplay).toHaveBeenCalledTimes(1)
    expect(usersDisplay.mock.calls[0][0].sort()).toEqual(['a1', 'b2'])
  })

  it('needs no request for primed users', async () => {
    primeUsers([{ id: 'c3', name: 'Ann Test' }])
    expect(await resolveUserNames(['c3', null])).toEqual({ c3: 'Ann Test' })
    expect(usersDisplay).not.toHaveBeenCalled()
  })

  it('keeps showing the id when the lookup fails, without asking again', async () => {
    usersDisplay.mockRejectedValueOnce(new Error('offline'))
    expect(await resolveUserNames(['x9'])).toEqual({ x9: 'x9' })
    userName('x9')
    await flush()
    expect(usersDisplay).toHaveBeenCalledTimes(1)
  })

  it('shows a dash for no user', () => {
    expect(userName(null)).toBe('—')
    expect(userInitials('')).toBe('?')
  })
})
