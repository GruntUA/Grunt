<script setup lang="ts">
// DataImport: values in the file the import can't convert (an unknown Select
// option, a Link nobody has, «активний» for a checkbox…) and what to store
// for each instead - {fieldname: {"value in the file": value}}.
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { AlertCircle, CheckCircle2, Loader2 } from '@lucide/vue'
import type { BaseFieldProps, DocField } from '@/types'
import api from '@/core/api/client'
import { getAsyncFieldComponent } from '@/core/fieldRegistry'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'

type ValueMap = Record<string, Record<string, unknown>>

interface FieldInfo {
  fieldname: string
  label: string
  fieldtype: string
  options: string | null
}

interface CheckResult {
  unresolved: Record<string, string[]>
  fields: Record<string, FieldInfo>
  warnings: string[]
}

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()
const { t } = useI18n()

const loading = ref(false)
const fetchError = ref('')
const result = ref<CheckResult | null>(null)

const readonly = computed(() => !!props.disabled || !!props.field.read_only)

function parse<T>(value: unknown, fallback: T): T {
  if (!value) return fallback
  if (typeof value === 'string') {
    try { return JSON.parse(value) as T } catch { return fallback }
  }
  return value as T
}

const valueMap = computed<ValueMap>(() => parse<ValueMap>(props.modelValue, {}))
const columnMapping = computed(() => parse<Record<string, string>>(props.doc?.mapping, {}))
const hasMapping = computed(() => Object.values(columnMapping.value).some(Boolean))

let timer: ReturnType<typeof setTimeout> | undefined
let requestId = 0

async function check() {
  const docId = props.doc?.id
  if (!docId || !props.doc?.file || !hasMapping.value) {
    result.value = null
    return
  }
  const id = ++requestId
  loading.value = true
  fetchError.value = ''
  try {
    const res = await api.get('/api/v1/method/grunt.api.v1.data_import.check_values', {
      params: { data_import_id: docId, mapping: JSON.stringify(columnMapping.value) },
    })
    if (id === requestId) result.value = res.data.data
  } catch (e: unknown) {
    const err = e as { response?: { data?: { error?: { message?: string } } } }
    if (id === requestId) fetchError.value = err.response?.data?.error?.message || t('Failed to check the values')
  } finally {
    if (id === requestId) loading.value = false
  }
}

watch(
  () => [props.doc?.id, props.doc?.file, props.doc?.delimiter, props.doc?.import_type,
    props.doc?.update_key, JSON.stringify(columnMapping.value)],
  () => {
    clearTimeout(timer)
    timer = setTimeout(check, 400)
  },
  { immediate: true },
)

const fieldsToMap = computed(() => {
  if (!result.value) return []
  return Object.entries(result.value.unresolved).map(([fieldname, values]) => {
    const info = result.value!.fields[fieldname]
    return { info, values, mapped: values.filter((v) => isSet(valueMap.value[fieldname]?.[v])).length }
  })
})

function isSet(value: unknown): boolean {
  return value !== undefined && value !== null && value !== ''
}

function editorField(info: FieldInfo, index: number): DocField {
  return {
    fieldname: `${info.fieldname}__value_${index}`,
    label: info.label,
    fieldtype: info.fieldtype,
    options: info.options ?? undefined,
  } as DocField
}

function setValue(fieldname: string, raw: string, value: unknown) {
  const next: ValueMap = { ...valueMap.value, [fieldname]: { ...(valueMap.value[fieldname] ?? {}) } }
  if (isSet(value)) next[fieldname][raw] = value
  else delete next[fieldname][raw]
  if (!Object.keys(next[fieldname]).length) delete next[fieldname]
  emit('update:modelValue', Object.keys(next).length ? next : null)
}
</script>

<template>
  <div class="space-y-3">
    <div v-if="!doc?.id || !doc?.file || !hasMapping" class="text-muted-foreground text-sm">
      {{ t('Map the columns first') }}
    </div>

    <div v-else-if="loading && !result" class="flex items-center gap-2 text-muted-foreground py-2">
      <Loader2 class="size-4 animate-spin" />
      {{ t('Checking the values…') }}
    </div>

    <div v-else-if="fetchError" role="alert"
      class="flex items-center gap-2 text-destructive py-3 px-4 bg-destructive/10 rounded-lg">
      <AlertCircle class="size-4 shrink-0" />
      {{ fetchError }}
    </div>

    <template v-else-if="result">
      <ul v-if="result.warnings.length"
        class="space-y-1 text-xs text-warning py-2 px-3 bg-warning/10 rounded-lg border border-warning/20">
        <li v-for="(w, i) in result.warnings" :key="i" class="flex items-start gap-2">
          <AlertCircle class="size-3.5 shrink-0 mt-0.5" />
          <span>{{ w }}</span>
        </li>
      </ul>

      <div v-if="!fieldsToMap.length" class="flex items-center gap-1.5 text-xs text-muted-foreground">
        <CheckCircle2 class="size-3.5 text-success" />
        {{ t('All values in the file are recognised') }}
      </div>

      <div v-for="group in fieldsToMap" :key="group.info.fieldname" class="space-y-1.5">
        <div class="flex items-center justify-between text-xs">
          <span class="font-medium">{{ group.info.label }}</span>
          <span class="text-muted-foreground">
            {{ t('{mapped} of {total} mapped', { mapped: group.mapped, total: group.values.length }) }}
          </span>
        </div>
        <div class="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow class="bg-muted/60">
                <TableHead class="w-[40%]">{{ t('In the file') }}</TableHead>
                <TableHead>{{ t('Store as') }}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow v-for="(raw, i) in group.values" :key="raw">
                <TableCell class="font-mono text-xs">{{ raw }}</TableCell>
                <TableCell>
                  <component
                    :is="getAsyncFieldComponent(group.info.fieldtype)"
                    :field="editorField(group.info, i)"
                    :model-value="valueMap[group.info.fieldname]?.[raw] ?? null"
                    :disabled="readonly"
                    @update:model-value="setValue(group.info.fieldname, raw, $event)"
                  />
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
        </div>
      </div>
    </template>
  </div>
</template>
