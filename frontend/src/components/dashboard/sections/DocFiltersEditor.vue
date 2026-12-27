<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { X } from '@lucide/vue'
import type { ActiveFilter, DocType, ListFilter } from '@/types'
import { OP_MAP, displayOp, filtersToRaw, splitFilterKey } from '@/core/filterOps'
import FilterBar from '@/components/views/FilterBar.vue'

/**
 * Edits a stored `{field__op: value}` filter dict of one DocType with the list's
 * filter bar. What the bar can't show (`@today-7d` tokens, unknown fields or
 * operators) is kept verbatim and listed below it, each with a remove button.
 */
const props = defineProps<{
  dt: DocType
  modelValue: Record<string, unknown> | null | undefined
  /** Remounts the filter bar when it changes (another widget or tile). */
  editorKey?: string
}>()

const emit = defineEmits<{
  /** `null` when no filter is left. */
  'update:modelValue': [value: Record<string, unknown> | null]
}>()

const { t } = useI18n()

const BACKEND_OPS = new Set(Object.values(OP_MAP))

const raw = computed<Record<string, unknown>>(() => props.modelValue ?? {})

const split = computed(() => {
  const editable: ActiveFilter[] = []
  const kept: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(raw.value)) {
    const [fieldname, backendOp] = splitFilterKey(key)
    const field = props.dt.fields.find(f => f.fieldname === fieldname)
    const list = Array.isArray(value) && (backendOp === 'in' || backendOp === 'nin')
    const scalar = typeof value === 'string' || typeof value === 'number'
    if (!field || !(scalar || list) || !BACKEND_OPS.has(backendOp) || String(value).startsWith('@')) {
      kept[key] = value
      continue
    }
    const text = list ? (value as unknown[]).join(',') : String(value)
    editable.push({
      fieldname, label: field.label, fieldtype: field.fieldtype,
      op: displayOp(backendOp, text), value: text,
    })
  }
  return { editable, kept }
})

function save(filters: Record<string, unknown>) {
  emit('update:modelValue', Object.keys(filters).length ? filters : null)
}

function onChange(active: ListFilter[]) {
  save({ ...split.value.kept, ...filtersToRaw(active) })
}

function removeKept(key: string) {
  const { [key]: _, ...rest } = raw.value
  save(rest)
}
</script>

<template>
  <FilterBar
    :key="`${editorKey ?? ''}:${dt.name}`"
    :fields="dt.fields"
    :initial-filters="split.editable"
    all-fields
    @change="onChange"
  />
  <div v-for="(value, key) in split.kept" :key="key" class="flex items-center gap-1 text-muted-foreground">
    <code class="truncate">{{ key }} = {{ JSON.stringify(value) }}</code>
    <button type="button" class="shrink-0 hover:text-destructive" :title="t('Delete')" @click="removeKept(String(key))">
      <X class="size-3" />
    </button>
  </div>
</template>
