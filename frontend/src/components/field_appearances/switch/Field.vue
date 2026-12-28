<script setup lang="ts">
import { useId } from 'vue'
import type { BaseFieldProps } from '@/types'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'

defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const id = useId()
</script>

<template>
  <div class="flex items-center gap-2">
    <Switch
      :id="id"
      :model-value="!!modelValue"
      :disabled="disabled || field.read_only"
      :aria-invalid="error ? true : undefined"
      @update:model-value="emit('update:modelValue', $event === true)"
    />
    <Label :for="id" :class="error && 'text-destructive'">
      {{ field.label }}
      <span v-if="field.required" class="text-destructive">*</span>
    </Label>
  </div>
</template>
