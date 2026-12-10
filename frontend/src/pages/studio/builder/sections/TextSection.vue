<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useId } from 'vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { Input } from '@/components/ui/input'
import { Separator } from '@/components/ui/separator'
import { Field, FieldGroup, FieldLabel, FieldLegend, FieldSet } from '@/components/ui/field'

const { field, updateField } = usePropertyEditor()
const { t } = useI18n()
const id = useId()
</script>

<template>
  <Separator class="!mb-3" />
  <FieldSet class="mb-4">
    <FieldLegend variant="label">{{ t('Text') }}</FieldLegend>
    <FieldGroup class="gap-3">
      <Field>
        <FieldLabel :for="`${id}-description`">{{ t('Description') }}</FieldLabel>
        <Input :id="`${id}-description`" :model-value="field.description ?? ''" @update:model-value="updateField('description', $event || undefined)" />
      </Field>
      <Field>
        <FieldLabel :for="`${id}-placeholder`">{{ t('Placeholder') }}</FieldLabel>
        <Input :id="`${id}-placeholder`" :model-value="field.placeholder ?? ''" @update:model-value="updateField('placeholder', $event || undefined)" />
      </Field>
      <Field>
        <FieldLabel :for="`${id}-documentation-url`">{{ t('Help link') }}</FieldLabel>
        <Input
          :id="`${id}-documentation-url`"
          type="url"
          :model-value="field.documentation_url ?? ''"
          placeholder="https://"
          @update:model-value="updateField('documentation_url', $event || undefined)"
        />
      </Field>
      <Field>
        <FieldLabel :for="`${id}-print-width`">{{ t('Print width') }}</FieldLabel>
        <Input
          :id="`${id}-print-width`"
          :model-value="field.print_width ?? ''"
          :placeholder="t('e.g. 30% or 40mm - a column of a printed table')"
          @update:model-value="updateField('print_width', $event || undefined)"
        />
      </Field>
      <Field>
        <FieldLabel :for="`${id}-depends-on`">{{ t('Depends On') }}</FieldLabel>
        <Input :id="`${id}-depends-on`" :model-value="field.depends_on ?? ''" placeholder="eval: doc.status == 'Active'" @update:model-value="updateField('depends_on', $event || undefined)" />
      </Field>
      <Field>
        <FieldLabel :for="`${id}-mandatory-depends-on`">{{ t('Mandatory Depends On') }}</FieldLabel>
        <Input :id="`${id}-mandatory-depends-on`" :model-value="field.mandatory_depends_on ?? ''" placeholder="eval: doc.type == 'Full'" @update:model-value="updateField('mandatory_depends_on', $event || undefined)" />
      </Field>
      <Field>
        <FieldLabel :for="`${id}-read-only-depends-on`">{{ t('Read Only Depends On') }}</FieldLabel>
        <Input :id="`${id}-read-only-depends-on`" :model-value="field.read_only_depends_on ?? ''" placeholder="eval: doc.status == 'Approved'" @update:model-value="updateField('read_only_depends_on', $event || undefined)" />
      </Field>
    </FieldGroup>
  </FieldSet>
</template>
