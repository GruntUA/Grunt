import { computed, type Ref } from 'vue'

import type { FieldChange } from '@/core/scripting/executor'
import type { DocType } from '@/types'
import i18n from '@/plugins/i18n'

const t = (key: string, params: Record<string, unknown> = {}): string => i18n.global.t(key, params)

interface UseFormDocumentViewParams {
  id: string | null
  dt: Ref<DocType | null>
  document: Ref<Record<string, unknown> | null>
  form: Ref<Record<string, unknown>>
  runOnChange: (change: FieldChange) => void
}

export function useFormDocumentView(params: UseFormDocumentViewParams) {
  const docTitle = computed(() => {
    if (!params.document.value) {
      return params.id ? '...' : t('New {doctype}', { doctype: params.dt.value?.label ?? '' })
    }

    // A singleton is one settings-like record: its id means nothing to people.
    if (params.dt.value?.is_singleton) return params.dt.value.label

    const titleField = params.dt.value?.title_field

    let titleValue = titleField ? params.document.value[titleField] : undefined
    // A DocType's label is a translatable source string, not data - show it
    // in the user's language (the list of DocTypes does too).
    if (params.dt.value?.name === 'DocType' && typeof titleValue === 'string' && titleValue) {
      titleValue = t(titleValue)
    }
    const nameValue = params.document.value.name
    return (titleValue as string) || (nameValue as string) || t('New {doctype}', { doctype: params.dt.value?.label ?? '' })
  })

  // A Button click never lands in the form: its previous click is kept here.
  const lastClicks = new Map<string, unknown>()

  function onFormUpdate(updated: Record<string, unknown>) {
    // A Button field's "value" is just a click (a timestamp): it fires
    // on_change but never lands in the document - or the form would turn
    // unsaved on every click.
    const buttons = new Set(
      (params.dt.value?.fields ?? []).filter((f) => f.fieldtype === 'Button').map((f) => f.fieldname),
    )
    const changes: FieldChange[] = []
    const values: Record<string, unknown> = {}
    for (const key of Object.keys(updated)) {
      const value = updated[key]
      if (buttons.has(key)) {
        const oldValue = lastClicks.get(key)
        if (value !== undefined && value !== oldValue) {
          lastClicks.set(key, value)
          changes.push({ field: key, value, oldValue })
        }
        continue
      }
      values[key] = value
      const oldValue = params.form.value[key]
      if (value !== oldValue) changes.push({ field: key, value, oldValue })
    }

    Object.assign(params.form.value, values)
    for (const change of changes) {
      params.runOnChange(change)
    }
  }

  return {
    docTitle,
    onFormUpdate,
  }
}
