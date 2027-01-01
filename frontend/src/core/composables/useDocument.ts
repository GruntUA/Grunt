import { ref, computed, watch } from 'vue'
import { useQuery, useMutation, useQueryClient } from '@tanstack/vue-query'
import { docsApi, type DeleteOptions } from '@/core/api/docs'
import { clearFormDraft } from '@/core/composables/useFormDraft'
import type { GruntDocument } from '@/types'

export function useDocument(doctype: string, id: string | null) {
  const queryClient = useQueryClient()

  const { data: document, isLoading, isError, refetch } = useQuery({
    queryKey: ['document', doctype, id],
    queryFn: () => docsApi.get(doctype, id!),
    enabled: computed(() => !!id),
  })

  const form = ref<Record<string, unknown>>({})
  const savedBaseline = ref<string>(JSON.stringify({}))

  const isDirty = computed(() =>
    JSON.stringify(form.value) !== savedBaseline.value
  )

  // A refetched copy (another user's save) never overwrites unsaved edits -
  // also the ones made while the request was in flight. Saving them over the
  // outdated copy is refused, and `reload()` brings the stored document.
  // The first copy always lands: before it the form holds no user edits, only
  // what the form wrote while it loaded (e.g. fetch_from clearing its fields).
  let loaded = false
  watch(document, (doc) => {
    if (doc && (!loaded || !isDirty.value)) {
      loaded = true
      form.value = { ...doc }
      savedBaseline.value = JSON.stringify(doc)
    }
  }, { immediate: true })

  const markClean = () => {
    savedBaseline.value = JSON.stringify(form.value)
  }

  const { mutateAsync: save, isPending: isSaving } = useMutation({
    mutationFn: () => id
      ? docsApi.update(doctype, id, form.value)
      : docsApi.create(doctype, form.value),
    onSuccess: (saved: GruntDocument) => {
      queryClient.setQueryData(['document', doctype, saved.id], saved)
      form.value = { ...saved }
      savedBaseline.value = JSON.stringify(saved)
      clearFormDraft(doctype, id)
      queryClient.invalidateQueries({ queryKey: ['documents', doctype] })
    }
  })

  /** Drop the edits (and their draft) and load the stored document again -
   *  after a save was refused as based on an outdated copy. The form is set
   *  here, not by the watcher: an unchanged refetch would not trigger it.
   *  A failed request keeps the edits and throws: the query still holds the
   *  last good copy, which is not the stored document. */
  const reload = async () => {
    const { data: fresh, error } = await refetch()
    if (error) throw error
    if (!fresh) return
    form.value = { ...fresh }
    savedBaseline.value = JSON.stringify(fresh)
    clearFormDraft(doctype, id)
  }

  const { mutateAsync: remove } = useMutation({
    mutationFn: (options?: DeleteOptions) => docsApi.delete(doctype, id!, options),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['documents', doctype] })
    }
  })

  const { mutateAsync: rename } = useMutation({
    mutationFn: (newId: string) => docsApi.rename(doctype, id!, newId),
    onSuccess: (saved: GruntDocument) => {
      queryClient.setQueryData(['document', doctype, saved.id], saved)
      queryClient.invalidateQueries({ queryKey: ['documents', doctype] })
    }
  })

  return { document, form, isLoading, isError, isDirty, isSaving, save, reload, remove, rename, markClean }
}
