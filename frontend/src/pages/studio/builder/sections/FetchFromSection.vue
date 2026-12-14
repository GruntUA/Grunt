<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useId } from 'vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { Input } from '@/components/ui/input'
import { Separator } from '@/components/ui/separator'
import { Checkbox } from '@/components/ui/checkbox'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'

const { t } = useI18n()

const { field, updateField } = usePropertyEditor()
const id = useId()
</script>

<template>
  <Separator class="!mb-3" />
  <Field class="mb-4">
    <FieldLabel :for="`${id}-fetch-from`">{{ t('Fetch From') }}</FieldLabel>
    <Input
      :id="`${id}-fetch-from`"
      :model-value="field.fetch_from ?? ''"
      :placeholder="t('e.g. link_field.source_field')"
      @update:model-value="updateField('fetch_from', $event || undefined)"
    />
    <FieldDescription>
      {{ t('Fill the value automatically from another document when a Link field is chosen.') }}
      {{ t('Format:') }} <code class="bg-muted px-1 rounded">link_field.source_field</code>
    </FieldDescription>
  </Field>
  <Field v-if="field.fetch_from" orientation="horizontal" class="mb-4">
    <Checkbox
      :id="`${id}-fetch-if-empty`"
      :model-value="!!field.fetch_if_empty"
      @update:model-value="updateField('fetch_if_empty', $event)"
    />
    <FieldLabel :for="`${id}-fetch-if-empty`" class="font-normal">{{ t('Only fill an empty field') }}</FieldLabel>
  </Field>
</template>
