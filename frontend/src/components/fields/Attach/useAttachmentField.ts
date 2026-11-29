/**
 * Shared logic for the Attach and Image fields: reads the stored file URL,
 * resolves its display name via the files API, and exposes select / remove.
 */
import { ref, computed, watch, inject } from 'vue'
import type { AttachmentResult } from '@/components/fields/Attach/attachment'
import { filesApi, type FileItem } from '@/core/api/files'
import { extractFileId, isExternalUrl, linkFilename } from '@/core/fileUtils'

export interface DocContext {
  doctype: string
  getId: () => string | null
}

interface AttachProps {
  field: { read_only?: boolean; quick_upload?: boolean }
  modelValue: unknown
  disabled?: boolean
}

export function useAttachmentField(
  props: AttachProps,
  emit: (e: 'update:modelValue', value: unknown) => void,
) {
  const docContext = inject<DocContext | null>('docContext', null)

  const isDisabled = computed(() => !!(props.disabled || props.field.read_only))

  const currentUrl = computed(() =>
    typeof props.modelValue === 'string' && props.modelValue ? props.modelValue : null,
  )

  /** A link to a file elsewhere, kept without downloading it. */
  const isExternal = computed(() => !!currentUrl.value && isExternalUrl(currentUrl.value))

  const filename = ref<string | null>(null)

  watch(
    currentUrl,
    async (url) => {
      if (!url) {
        filename.value = null
        return
      }
      const fileId = extractFileId(url)
      if (!fileId) {
        filename.value = linkFilename(url)
        return
      }
      try {
        const item = await filesApi.getById(fileId)
        filename.value = item?.filename ?? null
      } catch {
        filename.value = null
      }
    },
    { immediate: true },
  )

  /** Quick upload (`quick_upload`): no folder to choose - needs the form's document. */
  const quick = computed(() => !!props.field.quick_upload && !!docContext)

  function onSelect(result: AttachmentResult) {
    filename.value = result.filename
    emit('update:modelValue', result.url)
  }

  function remove() {
    emit('update:modelValue', null)
  }

  /** A quick upload's new file - into the field. */
  function onUploaded(items: FileItem[]) {
    const item = items[0]
    if (item) onSelect({ url: item.url, filename: item.filename, contentType: item.content_type, fileItem: item })
  }

  return { docContext, isDisabled, currentUrl, isExternal, filename, quick, onSelect, onUploaded, remove }
}
