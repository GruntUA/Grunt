import { describe, it, expect, vi } from 'vitest'
import { nextTick, ref } from 'vue'

import { onceLoaded } from '../onceLoaded'

describe('onceLoaded', () => {
  it('runs right away when the value is already there (a cached document)', () => {
    const cb = vi.fn()
    onceLoaded(ref({ id: 'C-1' }), cb)
    expect(cb).toHaveBeenCalledExactlyOnceWith({ id: 'C-1' })
  })

  it('waits for the first value', async () => {
    const source = ref<{ id: string } | null>(null)
    const cb = vi.fn()
    onceLoaded(source, cb)
    expect(cb).not.toHaveBeenCalled()
    source.value = { id: 'C-1' }
    await nextTick()
    expect(cb).toHaveBeenCalledExactlyOnceWith({ id: 'C-1' })
  })

  it('runs once - a refetched copy does not run it again', async () => {
    const source = ref<{ id: string } | null>(null)
    const cb = vi.fn()
    onceLoaded(source, cb)
    source.value = { id: 'C-1' }
    await nextTick()
    expect(cb).toHaveBeenCalledOnce()
    source.value = { id: 'C-1' }
    await nextTick()
    source.value = null
    await nextTick()
    source.value = { id: 'C-1' }
    await nextTick()
    expect(cb).toHaveBeenCalledOnce()
  })
})
