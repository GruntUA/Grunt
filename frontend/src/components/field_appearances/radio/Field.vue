<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { X } from '@lucide/vue'
import type { BaseFieldProps } from '@/types'
import { useSelectField } from '@/core/composables/useSelectField'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()
const { optionsWithCurrent, current, readonly, clearable } = useSelectField(props)
</script>

<template>
  <div class="flex min-h-9 items-center gap-2">
    <RadioGroup
      :model-value="current ?? ''"
      :disabled="readonly"
      :aria-label="field.label"
      :aria-invalid="error ? true : undefined"
      class="flex flex-wrap gap-x-5 gap-y-2"
      @update:model-value="emit('update:modelValue', $event)"
    >
      <Label
        v-for="opt in optionsWithCurrent"
        :key="opt.value"
        data-option
        :data-chosen="opt.value === current"
        class="font-normal"
      >
        <RadioGroupItem :value="opt.value" :aria-invalid="error ? true : undefined" />
        <Badge v-if="opt.tone" variant="outline" :class="['font-normal', opt.tone]">
          <component :is="opt.icon" v-if="opt.icon" class="size-3.5" />
          {{ opt.label }}
        </Badge>
        <template v-else>
          <component :is="opt.icon" v-if="opt.icon" class="size-4 text-muted-foreground" />
          {{ opt.label }}
        </template>
      </Label>
    </RadioGroup>
    <Button
      v-if="clearable"
      type="button"
      variant="ghost"
      size="icon-xs"
      class="text-muted-foreground"
      :aria-label="t('Clear')"
      @click="emit('update:modelValue', null)"
    >
      <X />
    </Button>
  </div>
</template>
