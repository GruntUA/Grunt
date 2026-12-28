<script setup lang="ts">
import type { BaseFieldProps } from '@/types'
import RatingSteps from '@/components/fields/Rating/RatingSteps.vue'
import { FACES, faceIndex } from './faces'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()
</script>

<template>
  <RatingSteps v-slot="{ step, max }" v-bind="props" @update:model-value="emit('update:modelValue', $event)">
    <component :is="FACES[faceIndex(step, max)]" class="size-5" />
  </RatingSteps>
</template>
