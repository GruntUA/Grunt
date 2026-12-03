import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import api from '@/core/api/client'

/** How often the status is asked for again while the index is being filled. */
const POLL_MS = 3000

interface SearchIndexStatus {
  rebuilding: boolean
  done?: number
  total?: number
}

/**
 * Progress of the search index refill the server runs after it found the
 * index out of step at start - searches meanwhile find only what is indexed
 * so far. Asked for while *active* is true, and again every few seconds until
 * the refill ends.
 */
export function useSearchIndexStatus(active: Ref<boolean>) {
  const status = ref<SearchIndexStatus>({ rebuilding: false })
  let timer: ReturnType<typeof setTimeout> | null = null

  function stop() {
    if (timer) clearTimeout(timer)
    timer = null
  }

  async function refresh() {
    stop()
    try {
      const res = await api.get('/api/v1/method/grunt.api.v1.search.search_index_status')
      status.value = res.data?.data ?? { rebuilding: false }
    } catch {
      status.value = { rebuilding: false }
    }
    if (active.value && status.value.rebuilding) timer = setTimeout(refresh, POLL_MS)
  }

  watch(active, (on) => (on ? void refresh() : stop()), { immediate: true })
  onScopeDispose(stop)

  const percent = computed(() => {
    const { done = 0, total = 0 } = status.value
    return total ? Math.floor((done / total) * 100) : 0
  })

  return {
    rebuilding: computed(() => status.value.rebuilding),
    done: computed(() => status.value.done ?? 0),
    total: computed(() => status.value.total ?? 0),
    percent,
  }
}
