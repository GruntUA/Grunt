<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, useId } from 'vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { Checkbox } from '@/components/ui/checkbox'
import { Separator } from '@/components/ui/separator'
import { Field, FieldGroup, FieldLabel, FieldLegend, FieldSet } from '@/components/ui/field'
import type { DocField } from '@/types'

const { field, updateField } = usePropertyEditor()
const { t } = useI18n()
const id = useId()

const FLAGS: { key: keyof DocField; label: string }[] = [
  { key: 'required', label: 'Required' },
  { key: 'hidden', label: 'Hidden' },
  { key: 'read_only', label: 'Read Only' },
  { key: 'bold', label: 'Bold' },
  { key: 'unique', label: 'Unique' },
  { key: 'index', label: 'Index' },
  { key: 'no_history', label: 'No history' },
  { key: 'no_copy', label: "Don't copy" },
  { key: 'set_only_once', label: 'Set only once' },
  { key: 'print_hide', label: 'Hide in print' },
  { key: 'print_hide_if_no_value', label: 'Hide in print if empty' },
]
// Attach / Image / RichText: upload without choosing a folder (My files / Attachments / …).
const FILE_FLAGS: typeof FLAGS = [{ key: 'quick_upload', label: 'Quick upload' }]
const flags = computed(() =>
  ['Attach', 'Image', 'RichText'].includes(field.value.fieldtype) ? [...FLAGS, ...FILE_FLAGS] : FLAGS,
)
</script>

<template>
  <Separator class="!mb-3" />
  <FieldSet class="mb-4">
    <FieldLegend variant="label">{{ t('Flags') }}</FieldLegend>
    <FieldGroup class="gap-3">
      <Field v-for="flag in flags" :key="flag.key" orientation="horizontal" :data-disabled="flag.key === 'index' && !!field.unique">
        <Checkbox
          :id="`${id}-${flag.key}`"
          :model-value="!!field[flag.key]"
          :disabled="flag.key === 'index' && !!field.unique"
          @update:model-value="updateField(flag.key, $event)"
        />
        <FieldLabel :for="`${id}-${flag.key}`" class="font-normal">{{ t(flag.label) }}</FieldLabel>
      </Field>
    </FieldGroup>
  </FieldSet>
</template>
