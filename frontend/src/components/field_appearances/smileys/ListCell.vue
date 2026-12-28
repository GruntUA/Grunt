<script setup lang="ts">
import type { DocField, DocTypeStatusConfig } from '@/types'
import { ratingMax } from '@/components/fields/Rating/scale'
import { FACES, faceIndex } from './faces'

defineProps<{
  value: unknown
  row: Record<string, unknown>
  field: DocField
  statusConfig?: DocTypeStatusConfig | null
}>()
</script>

<template>
  <span v-if="value !== null && value !== undefined && value !== ''" class="inline-flex items-center gap-1">
    <component :is="FACES[faceIndex(Number(value), ratingMax(field))]" class="size-4" aria-hidden="true" />
    <span class="text-muted-foreground tabular-nums">{{ value }}</span>
  </span>
  <span v-else class="text-muted-foreground/30">—</span>
</template>
