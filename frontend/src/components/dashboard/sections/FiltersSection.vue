<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { DocType } from '@/types'
import { useDocTypeStore } from '@/stores/doctype'
import { useWidgetPropertyEditor } from '@/core/composables/useWidgetPropertyEditor'
import { Field, FieldLabel } from '@/components/ui/field'
import DocFiltersEditor from './DocFiltersEditor.vue'
import { isReportSourced } from './widgetHelpers'

const { t } = useI18n()
const dtStore = useDocTypeStore()
const { widget, updateWidget } = useWidgetPropertyEditor()

const dt = ref<DocType | null>(null)
watch(() => widget.value.ref_doctype, async (name) => {
  dt.value = name ? await dtStore.get(name).catch(() => null) : null
}, { immediate: true })

const filters = computed<Record<string, unknown>>(() => {
  const f: unknown = widget.value.filters
  if (typeof f === 'string') {
    try { return JSON.parse(f || '{}') } catch { return {} }
  }
  return (f as Record<string, unknown>) ?? {}
})
</script>

<template>
  <Field v-if="!isReportSourced(widget) && dt" class="mb-4">
    <FieldLabel>{{ t('Filters') }}</FieldLabel>
    <DocFiltersEditor
      :dt="dt"
      :model-value="filters"
      :editor-key="widget.id"
      @update:model-value="updateWidget('filters', $event)"
    />
  </Field>
</template>
