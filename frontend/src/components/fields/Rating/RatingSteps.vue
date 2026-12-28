<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BaseFieldProps } from '@/types'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { ratingMax } from './scale'

/** A button per step of the scale; the slot draws what is on it. */
const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()

const max = computed(() => ratingMax(props.field))
const value = computed(() => {
  const v = props.modelValue
  return v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v)
})
/** A half, or a value above the scale, has no button of its own - it is written beside them. */
const between = computed(() => value.value !== null && !(Number.isInteger(value.value) && value.value >= 1 && value.value <= max.value))

// The chosen step pressed again clears an optional field; a required one keeps its value.
function choose(step: unknown) {
  if (step) emit('update:modelValue', Number(step))
  else if (!props.field.required) emit('update:modelValue', null)
}
</script>

<template>
  <div class="flex min-h-9 items-center gap-2">
    <ToggleGroup
      type="single"
      variant="outline"
      :spacing="1"
      :model-value="value === null ? '' : String(value)"
      :disabled="disabled || field.read_only"
      :aria-label="field.label"
      :aria-invalid="error ? true : undefined"
      class="flex-wrap"
      @update:model-value="choose"
    >
      <ToggleGroupItem
        v-for="i in max"
        :key="i"
        :value="String(i)"
        data-option
        :aria-label="t('Rate {n}', { n: i })"
        class="min-w-9 px-2 tabular-nums"
      >
        <slot :step="i" :max="max" />
      </ToggleGroupItem>
    </ToggleGroup>
    <span v-if="between" class="text-muted-foreground tabular-nums">{{ value }}</span>
  </div>
</template>
