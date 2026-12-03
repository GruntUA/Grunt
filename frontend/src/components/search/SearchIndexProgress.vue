<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { Progress } from '@/components/ui/progress'

defineProps<{ percent: number; done: number; total: number }>()

const { t } = useI18n()
</script>

<template>
  <div class="flex flex-col gap-1.5 text-xs text-muted-foreground">
    <span>
      {{ t('Search index is being rebuilt: {percent}% ({done} of {total}). Results may be incomplete.', {
        percent: String(percent),
        done: done.toLocaleString(),
        total: total.toLocaleString(),
      }) }}
    </span>
    <Progress :model-value="percent" />
  </div>
</template>
