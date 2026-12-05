<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useId } from 'vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Separator } from '@/components/ui/separator'
import { Field, FieldContent, FieldDescription, FieldLabel } from '@/components/ui/field'

const { field, updateField } = usePropertyEditor()
const { t } = useI18n()
const id = useId()
</script>

<template>
  <Separator class="!mb-3" />
  <p class="font-semibold text-muted-foreground uppercase tracking-wide mb-3">Default</p>
  <div class="mb-4">
    <Input
      :model-value="String(field.default ?? '')"
      placeholder="Default value"
      class="w-full"
      @update:model-value="updateField('default', $event || undefined)"
    />
  </div>
  <Field orientation="horizontal" class="mb-4">
    <Checkbox
      :id="`${id}-remember-last`"
      :model-value="!!field.remember_last_selected_value"
      @update:model-value="updateField('remember_last_selected_value', $event)"
    />
    <FieldContent>
      <FieldLabel :for="`${id}-remember-last`" class="font-normal">{{ t('Remember the last value') }}</FieldLabel>
      <FieldDescription>{{ t('A new document starts with the value the user saved last time, unless there is a default.') }}</FieldDescription>
    </FieldContent>
  </Field>
</template>
