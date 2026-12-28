<script setup lang="ts">
import type { DocField, DocTypeStatusConfig } from '@/types'
import { ratingMax } from '@/components/fields/Rating/scale'

defineProps<{
  value: unknown
  row: Record<string, unknown>
  field: DocField
  statusConfig?: DocTypeStatusConfig | null
}>()
</script>

<template>
  <span v-if="value !== null && value !== undefined && value !== ''" class="tabular-nums">{{ value }} <span class="text-muted-foreground">/ {{ ratingMax(field) }}</span></span>
  <span v-else class="text-muted-foreground/30">—</span>
</template>
