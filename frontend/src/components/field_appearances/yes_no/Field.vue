<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BaseFieldProps } from '@/types'
import { Label } from '@/components/ui/label'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()

// An empty Check is stored as false, so it reads "No" here too.
const current = computed(() => (props.modelValue ? 'yes' : 'no'))
const options = computed(() => [{ value: 'yes', label: t('Yes') }, { value: 'no', label: t('No') }])
</script>

<template>
  <RadioGroup
    :model-value="current"
    :disabled="disabled || field.read_only"
    :aria-label="field.label"
    :aria-invalid="error ? true : undefined"
    class="flex min-h-9 items-center gap-5"
    @update:model-value="emit('update:modelValue', $event === 'yes')"
  >
    <Label v-for="opt in options" :key="opt.value" data-option :data-chosen="opt.value === current" class="font-normal">
      <RadioGroupItem :value="opt.value" />
      {{ opt.label }}
    </Label>
  </RadioGroup>
</template>
