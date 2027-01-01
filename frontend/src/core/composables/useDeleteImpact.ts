import { computed, ref, toValue, type MaybeRefOrGetter } from 'vue'
import { docsApi, type DeleteImpact, type DeleteOptions } from '@/core/api/docs'

/**
 * The state of a delete dialog: what links to the documents, what happens to
 * each link (DocField.on_delete), and what the person chose - a replacement or
 * an answer for the fields that ask. Drawn by DeleteImpactPanel.
 *
 * It is about the documents it was opened for (`names`), which are the ones to
 * delete: a list selection may still change behind the dialog.
 */
export function useDeleteImpact(
  doctype: MaybeRefOrGetter<string | undefined>,
  ids: MaybeRefOrGetter<string[]>,
) {
  const names = ref<string[]>([])
  const impact = ref<DeleteImpact | null>(null)
  const loading = ref(false)
  const failed = ref(false)
  const replaceWith = ref('')
  const linkActions = ref<Record<string, string>>({})
  const acknowledged = ref(false)
  let request = 0

  async function load() {
    const dt = toValue(doctype)
    if (!dt || !names.value.length) return
    const current = ++request
    loading.value = true
    failed.value = false
    try {
      const result = await docsApi.getDeleteImpact(dt, names.value, linkActions.value)
      if (current === request) {
        impact.value = result
        acknowledged.value = false // given for what was shown before
      }
    } catch {
      if (current === request) failed.value = true
    } finally {
      if (current === request) loading.value = false
    }
  }

  function reset() {
    request++ // a late answer belongs to a closed dialog
    names.value = []
    impact.value = null
    loading.value = false
    failed.value = false
    replaceWith.value = ''
    linkActions.value = {}
    acknowledged.value = false
  }

  function open() {
    reset()
    names.value = [...toValue(ids)]
    return load()
  }

  /** Deleting dependents may reach further documents - so the impact is read again. */
  function choose(key: string, action: string) {
    linkActions.value = { ...linkActions.value, [key]: action }
    acknowledged.value = false
    return load()
  }

  const groups = computed(() => impact.value?.groups ?? [])
  const hasRefs = computed(() => groups.value.length > 0)
  const replaceIsSelf = computed(() => !!replaceWith.value && names.value.includes(replaceWith.value))
  const canReassign = computed(() => !!replaceWith.value && !replaceIsSelf.value)
  const needsAck = computed(() => groups.value.some((g) => g.policy === 'keep' || g.policy === 'cascade'))
  const canDelete = computed(() => {
    if (loading.value || failed.value || replaceIsSelf.value) return false
    if (canReassign.value || !hasRefs.value) return true
    if (impact.value?.blocked || groups.value.some((g) => g.policy === 'ask')) return false
    return !needsAck.value || acknowledged.value
  })

  const options = computed<DeleteOptions>(() => {
    if (canReassign.value) return { replaceWith: replaceWith.value }
    return Object.keys(linkActions.value).length ? { linkActions: linkActions.value } : {}
  })

  return {
    doctype: computed(() => toValue(doctype) ?? ''),
    names, impact, groups, loading, failed, replaceWith, linkActions, acknowledged,
    hasRefs, replaceIsSelf, canReassign, needsAck, canDelete, options,
    open, load, reset, choose,
  }
}

export type DeleteImpactState = ReturnType<typeof useDeleteImpact>
