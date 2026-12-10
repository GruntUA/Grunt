<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useId } from 'vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { Input } from '@/components/ui/input'
import { Separator } from '@/components/ui/separator'
import { Field, FieldGroup, FieldLabel } from '@/components/ui/field'

const { field, updateField } = usePropertyEditor()
const id = useId()
const { t } = useI18n()

const toNumber = (v: string | number) => (v === '' ? undefined : Number(v))
</script>

<template>
  <Separator class="!mb-3" />
  <FieldGroup class="mb-4 grid grid-cols-2 gap-3">
    <Field>
      <FieldLabel :for="`${id}-min-length`">{{ t('Min length') }}</FieldLabel>
      <Input
        :id="`${id}-min-length`"
        type="number"
        min="0"
        :model-value="field.min_length ?? ''"
        @update:model-value="(v: string | number) => updateField('min_length', toNumber(v))"
      />
    </Field>
    <Field>
      <FieldLabel :for="`${id}-max-length`">{{ t('Max Length') }}</FieldLabel>
      <Input
        :id="`${id}-max-length`"
        type="number"
        min="1"
        :model-value="field.max_length ?? ''"
        placeholder="255"
        @update:model-value="(v: string | number) => updateField('max_length', toNumber(v))"
      />
    </Field>
  </FieldGroup>
</template>
