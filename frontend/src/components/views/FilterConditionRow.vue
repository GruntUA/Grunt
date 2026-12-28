<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { DocField } from '@/types'
import { newRow, withOp, type DraftRow } from '@/core/filterDraft'
import { NO_VALUE_OPS, opLabel } from '@/core/filterOps'
import { getFilterConfig } from '@/core/filterRegistry'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'

/** One filter condition: field, operator, value. The slot takes a button at the end. */
const props = defineProps<{ fields: DocField[] }>()
const row = defineModel<DraftRow>({ required: true })
defineEmits<{ submit: [] }>()

const { t } = useI18n()

const field = computed(() => props.fields.find((f) => f.fieldname === row.value.fieldname))
const config = computed(() => getFilterConfig(field.value?.fieldtype ?? '_default'))

function setField(fieldname: string) {
  row.value = newRow(props.fields.find((f) => f.fieldname === fieldname))
}

// An input may emit its value and its title in one tick - before the parent
// hands the first change back - so both are written to the same object.
let draft = row.value
watch(row, (v) => { draft = v }, { flush: 'sync' })
function patch(change: Partial<DraftRow>) {
  draft = { ...draft, ...change }
  row.value = draft
}
</script>

<template>
  <div class="flex flex-wrap sm:flex-nowrap items-center gap-2">
    <Select :model-value="row.fieldname" @update:model-value="(v: unknown) => setField(String(v))">
      <SelectTrigger class="w-[calc(50%-1.75rem)] sm:w-36 shrink-0" :aria-label="t('Field')">
        <SelectValue :placeholder="t('Field')" />
      </SelectTrigger>
      <SelectContent>
        <SelectItem v-for="f in fields" :key="f.fieldname" :value="f.fieldname">{{ f.label }}</SelectItem>
      </SelectContent>
    </Select>

    <Select :model-value="row.op" @update:model-value="(v: unknown) => { row = withOp(row, String(v)) }">
      <SelectTrigger class="w-[calc(50%-1.75rem)] sm:w-36 shrink-0" :aria-label="t('Operator')">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem v-for="op in config.operators" :key="op" :value="op">{{ opLabel(op, t) }}</SelectItem>
      </SelectContent>
    </Select>

    <div class="order-last basis-full sm:order-none sm:basis-auto flex-1 min-w-0">
      <component
        :is="config.filterInput"
        v-if="field && !(row.op in NO_VALUE_OPS)"
        :field="field"
        :model-value="row.value"
        :display-value="row.displayValue"
        :op="row.op"
        @update:model-value="patch({ value: $event })"
        @update:display-value="patch({ displayValue: $event })"
        @submit="$emit('submit')"
      />
    </div>
    <slot />
  </div>
</template>
