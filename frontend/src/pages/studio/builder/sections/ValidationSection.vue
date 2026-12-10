<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { ref, onMounted, computed, useId, watch } from 'vue'
import { CircleCheck, CircleX } from '@lucide/vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { metaApi, type ValidatorInfo } from '@/core/api/meta'
import { isDateType } from '@/core/fieldRegistry'
import { boundDate, fieldValueError } from '@/components/fields/Table/useTableCell'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel, FieldLegend, FieldSet } from '@/components/ui/field'

const { t } = useI18n()

const { field, updateField } = usePropertyEditor()
const id = useId()

const allValidators = ref<ValidatorInfo[]>([])
onMounted(async () => {
  try {
    allValidators.value = await metaApi.listValidators()
  } catch {}
})

const NONE = '__none__'
const CUSTOM = '__custom__'

const validatorOptions = computed(() => {
  const applicable = allValidators.value.filter(
    v => v.field_types.includes(field.value.fieldtype)
  )
  return [
    { value: NONE, label: t('— not set —') },
    ...applicable.map(v => ({ value: v.name, label: v.label })),
  ]
})

const hasValidators = computed(() => validatorOptions.value.length > 1)
const isDate = computed(() => isDateType(field.value.fieldtype))

// Ready-made formats - a regex without writing one
const PRESETS = computed(() => [
  { value: '^\\d+$', label: t('Digits only') },
  { value: '^\\d{8}$', label: t('EDRPOU code (8 digits)') },
  { value: '^\\d{10}$', label: t('Taxpayer number (10 digits)') },
  { value: '^UA\\d{27}$', label: t('IBAN (UA + 27 digits)') },
  { value: '^\\+?\\d{10,15}$', label: t('Phone number (digits, optional +)') },
  { value: '^\\d{5}$', label: t('Postal code (5 digits)') },
  { value: '^[A-Za-z0-9_-]+$', label: t('Latin letters, digits, - and _') },
  { value: "^[А-ЩЬЮЯҐЄІЇа-щьюяґєії'’ -]+$", label: t('Ukrainian letters') },
])
// "Own regular expression" picked with no regex typed yet, or over a preset
const customMode = ref(false)
watch(() => field.value.fieldname, () => { customMode.value = false })
const preset = computed(() => {
  if (customMode.value) return CUSTOM
  if (!field.value.regex) return NONE
  return PRESETS.value.some(p => p.value === field.value.regex) ? field.value.regex : CUSTOM
})
function pickPreset(value: unknown) {
  customMode.value = value === CUSTOM
  if (value === NONE) updateField('regex', undefined)
  else if (value !== CUSTOM) updateField('regex', String(value))
}

const regexError = computed(() => {
  if (!field.value.regex) return ''
  try {
    new RegExp(field.value.regex)
    return ''
  } catch {
    return t('Not a valid regular expression')
  }
})

function badBound(value: string | undefined): boolean {
  return !!value && boundDate(value) === null
}

// Try a value against every rule of the field, as the form will
const sample = ref('')
const sampleResult = computed(() => {
  if (!sample.value) return null
  if (regexError.value) return regexError.value
  return fieldValueError(field.value, sample.value) ?? ''
})
</script>

<template>
  <Separator class="!mb-3" />
  <FieldSet class="mb-4">
    <FieldLegend variant="label">{{ t('Validation') }}</FieldLegend>
    <FieldGroup class="gap-3">
      <Field v-if="hasValidators">
        <FieldLabel :for="`${id}-validator`">{{ t('Validator') }}</FieldLabel>
        <Select :model-value="field.validator || NONE" @update:model-value="updateField('validator', $event === NONE ? undefined : $event)">
          <SelectTrigger :id="`${id}-validator`" class="w-full">
            <SelectValue :placeholder="t('— not set —')" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem v-for="opt in validatorOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</SelectItem>
          </SelectContent>
        </Select>
      </Field>

      <template v-if="isDate">
        <div class="grid grid-cols-2 gap-3">
          <Field :data-invalid="badBound(field.min_date) || undefined">
            <FieldLabel :for="`${id}-min-date`">{{ t('Not earlier than') }}</FieldLabel>
            <Input
              :id="`${id}-min-date`"
              :model-value="field.min_date ?? ''"
              placeholder="2026-01-01"
              @update:model-value="updateField('min_date', String($event).trim() || undefined)"
            />
          </Field>
          <Field :data-invalid="badBound(field.max_date) || undefined">
            <FieldLabel :for="`${id}-max-date`">{{ t('Not later than') }}</FieldLabel>
            <Input
              :id="`${id}-max-date`"
              :model-value="field.max_date ?? ''"
              placeholder="today"
              @update:model-value="updateField('max_date', String($event).trim() || undefined)"
            />
          </Field>
        </div>
        <FieldDescription>{{ t('A date (2026-01-31) or a day relative to today: today, today-30, today+7') }}</FieldDescription>
      </template>

      <template v-else>
        <Field>
          <FieldLabel :for="`${id}-preset`">{{ t('Value format') }}</FieldLabel>
          <Select :model-value="preset" @update:model-value="pickPreset">
            <SelectTrigger :id="`${id}-preset`" class="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem :value="NONE">{{ t('— not set —') }}</SelectItem>
              <SelectItem v-for="p in PRESETS" :key="p.value" :value="p.value">{{ p.label }}</SelectItem>
              <SelectItem :value="CUSTOM">{{ t('Own regular expression') }}</SelectItem>
            </SelectContent>
          </Select>
        </Field>
        <Field :data-invalid="!!regexError || undefined">
          <FieldLabel :for="`${id}-regex`">{{ t('Regex') }}</FieldLabel>
          <Input
            :id="`${id}-regex`"
            :model-value="field.regex ?? ''"
            placeholder="^[A-Z].*"
            class="font-mono"
            @update:model-value="updateField('regex', $event || undefined)"
          />
          <FieldError v-if="regexError">{{ regexError }}</FieldError>
        </Field>
      </template>

      <Field>
        <FieldLabel :for="`${id}-message`">{{ t('Error message') }}</FieldLabel>
        <Input
          :id="`${id}-message`"
          :model-value="field.validation_message ?? ''"
          :placeholder="t('Shown instead of the default message')"
          @update:model-value="updateField('validation_message', String($event) || undefined)"
        />
      </Field>

      <Field>
        <FieldLabel :for="`${id}-sample`">{{ t('Check a value') }}</FieldLabel>
        <Input :id="`${id}-sample`" v-model="sample" :type="isDate ? 'date' : 'text'" />
        <p v-if="sampleResult === ''" class="flex items-center gap-1.5 text-green-600 dark:text-emerald-400">
          <CircleCheck class="size-4" /> {{ t('The value passes') }}
        </p>
        <p v-else-if="sampleResult" class="flex items-center gap-1.5 text-destructive">
          <CircleX class="size-4" /> {{ sampleResult }}
        </p>
      </Field>
    </FieldGroup>
  </FieldSet>
</template>
