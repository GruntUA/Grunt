import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'

const h = vi.hoisted(() => ({ replies: [] as unknown[], get: vi.fn() }))
vi.mock('@/core/api/client', () => ({ default: { request: (cfg: { url: string }) => h.get(cfg.url) } }))

import { useSearchIndexStatus } from '@/core/composables/useSearchIndexStatus'

const flush = async () => {
  for (let i = 0; i < 3; i++) await nextTick()
}

describe('useSearchIndexStatus', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    h.get.mockReset()
    h.get.mockImplementation(async () => ({ data: { data: h.replies.shift() } }))
  })
  afterEach(() => vi.useRealTimers())

  it('polls while the index is being rebuilt and stops when it is done', async () => {
    h.replies = [
      { rebuilding: true, done: 250, total: 1000 },
      { rebuilding: true, done: 999, total: 1000 },
      { rebuilding: false },
    ]
    const scope = effectScope()
    const s = scope.run(() => useSearchIndexStatus(ref(true)))!
    await flush()
    expect(s.rebuilding.value).toBe(true)
    expect(s.percent.value).toBe(25)

    await vi.advanceTimersByTimeAsync(3000)
    expect(s.percent.value).toBe(99) // floored: not 100 before it is done

    await vi.advanceTimersByTimeAsync(3000)
    expect(s.rebuilding.value).toBe(false)
    await vi.advanceTimersByTimeAsync(10000)
    expect(h.get).toHaveBeenCalledTimes(3)
    scope.stop()
  })

  it('asks only while active', async () => {
    h.replies = [{ rebuilding: true, done: 1, total: 2 }, { rebuilding: true, done: 1, total: 2 }]
    const active = ref(false)
    const scope = effectScope()
    scope.run(() => useSearchIndexStatus(active))
    await flush()
    expect(h.get).not.toHaveBeenCalled()

    active.value = true
    await flush()
    expect(h.get).toHaveBeenCalledTimes(1)
    active.value = false
    await flush()
    await vi.advanceTimersByTimeAsync(10000)
    expect(h.get).toHaveBeenCalledTimes(1)
    scope.stop()
  })
})
