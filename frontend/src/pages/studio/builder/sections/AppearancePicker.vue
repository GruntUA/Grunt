<script setup lang="ts">
import { computed, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { getAppearancesFor, missingRequirements } from '@/core/fieldAppearances'
import ActionIcon from '@/components/views/actions/ActionIcon.vue'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'

/** The type's own look; stored as no appearance at all. */
const DEFAULT = 'default'

/** Names of the properties an appearance may require, as the panel shows them. */
const PROPERTY_LABELS: Record<string, string> = { min_value: 'Min', max_value: 'Max' }

const { field, updateField } = usePropertyEditor()
const { t } = useI18n()
const id = useId()

const appearances = computed(() => getAppearancesFor(field.value.fieldtype))
const chosen = computed(() => appearances.value.find((a) => a.name === field.value.appearance))
/** Stored, but its app is gone or it doesn't draw this type. */
const unavailable = computed(() => (field.value.appearance && !chosen.value ? field.value.appearance : null))
const missing = computed(() =>
  chosen.value ? missingRequirements(chosen.value, field.value).map((key) => t(PROPERTY_LABELS[key] ?? key)) : [],
)
</script>

<template>
  <Field v-if="appearances.length || unavailable">
    <FieldLabel :for="`${id}-appearance`">{{ t('Appearance') }}</FieldLabel>
    <Select
      :model-value="field.appearance || DEFAULT"
      @update:model-value="updateField('appearance', $event === DEFAULT ? null : $event)"
    >
      <SelectTrigger :id="`${id}-appearance`" class="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem :value="DEFAULT">{{ t('Default') }}</SelectItem>
        <SelectItem v-for="a in appearances" :key="a.name" :value="a.name"><ActionIcon :name="a.icon" />{{ t(a.label) }}</SelectItem>
        <SelectItem v-if="unavailable" :value="unavailable">{{ t('{name} (not available)', { name: unavailable }) }}</SelectItem>
      </SelectContent>
    </Select>
    <FieldDescription v-if="missing.length">{{ t('Set first: {fields}', { fields: missing.join(', ') }) }}</FieldDescription>
  </Field>
</template>
