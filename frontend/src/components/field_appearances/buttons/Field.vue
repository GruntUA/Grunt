<script setup lang="ts">
import type { BaseFieldProps } from '@/types'
import { useSelectField } from '@/core/composables/useSelectField'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { optionsWithCurrent, current, readonly } = useSelectField(props)

// The chosen button pressed again clears an optional field; a required one keeps its value.
function choose(value: unknown) {
  if (value) emit('update:modelValue', value)
  else if (!props.field.required) emit('update:modelValue', null)
}
</script>

<template>
  <ToggleGroup
    type="single"
    variant="outline"
    :model-value="current ?? ''"
    :disabled="readonly"
    :aria-label="field.label"
    :aria-invalid="error ? true : undefined"
    class="max-w-full flex-wrap"
    @update:model-value="choose"
  >
    <ToggleGroupItem
      v-for="opt in optionsWithCurrent"
      :key="opt.value"
      :value="opt.value"
      data-option
      :data-chosen="opt.value === current"
      :class="['font-normal', opt.value === current && opt.tone]"
    >
      <component :is="opt.icon" v-if="opt.icon" class="size-4" />
      {{ opt.label }}
    </ToggleGroupItem>
  </ToggleGroup>
</template>
