<script setup lang="ts">
import type { BaseFieldProps } from '@/types'
import RatingSteps from '@/components/fields/Rating/RatingSteps.vue'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()
</script>

<template>
  <RatingSteps v-slot="{ step }" v-bind="props" @update:model-value="emit('update:modelValue', $event)">
    {{ step }}
  </RatingSteps>
</template>
