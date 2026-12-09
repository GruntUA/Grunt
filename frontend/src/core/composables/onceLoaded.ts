import { toValue, watch, type WatchSource } from 'vue'

/** Runs `cb` once, with the first value of `source` that is not null:
 *  right away when it already holds one (a document in the query cache when
 *  the form mounts again), otherwise when it arrives. A plain watch would
 *  wait for a change that a cached copy never makes. */
export function onceLoaded<T>(
  source: WatchSource<T | null | undefined>,
  cb: (value: T) => unknown,
): void {
  const current = toValue(source)
  if (current != null) {
    void cb(current)
    return
  }
  const stop = watch(source, (value) => {
    if (value == null) return
    stop()
    void cb(value)
  })
}
