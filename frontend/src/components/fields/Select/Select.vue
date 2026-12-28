<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { X } from '@lucide/vue'
import type { BaseFieldProps } from '@/types'
import { useSelectField } from '@/core/composables/useSelectField'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Select as ShadcnSelect,
  SelectContent,
  SelectItem,
  SelectTrigger,
} from '@/components/ui/select'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()
const { options, current, readonly, clearable } = useSelectField(props)

const currentOption = computed(() => options.value.find((o) => o.value === current.value) ?? null)
</script>

<template>
  <div v-if="readonly && currentOption?.tone" class="flex min-h-9 items-center">
    <Badge variant="outline" :class="['font-normal', currentOption.tone]">
      <component :is="currentOption.icon" v-if="currentOption.icon" class="size-3.5" />
      {{ currentOption.label }}
    </Badge>
  </div>

  <div v-else class="relative w-full">
    <ShadcnSelect
      :model-value="current"
      :disabled="readonly"
      @update:model-value="emit('update:modelValue', $event)"
    >
      <SelectTrigger
        class="w-full"
        :class="[clearable && 'pr-14', field.bold && 'font-medium']"
        :aria-invalid="error ? true : undefined"
        :aria-label="field.label"
      >
        <Badge v-if="currentOption?.tone" variant="outline" :class="['font-normal', currentOption.tone]">
          <component :is="currentOption.icon" v-if="currentOption.icon" class="size-3.5" />
          {{ currentOption.label }}
        </Badge>
        <span v-else-if="currentOption" class="flex items-center gap-2">
          <component :is="currentOption.icon" v-if="currentOption.icon" class="size-4 text-muted-foreground" />
          {{ currentOption.label }}
        </span>
        <span v-else class="text-muted-foreground">{{ field.placeholder ?? t('— Select —') }}</span>
      </SelectTrigger>
      <SelectContent>
        <SelectItem v-for="opt in options" :key="opt.value" :value="opt.value">
          <Badge v-if="opt.tone" variant="outline" :class="['font-normal', opt.tone]">
            <component :is="opt.icon" v-if="opt.icon" class="size-3.5" />
            {{ opt.label }}
          </Badge>
          <template v-else>
            <component :is="opt.icon" v-if="opt.icon" class="size-4" />
            {{ opt.label }}
          </template>
        </SelectItem>
      </SelectContent>
    </ShadcnSelect>

    <Button
      v-if="clearable"
      type="button"
      variant="ghost"
      size="icon-xs"
      class="absolute top-1/2 right-8 -translate-y-1/2 text-muted-foreground"
      :aria-label="t('Clear')"
      tabindex="-1"
      @pointerdown.stop.prevent="emit('update:modelValue', null)"
    >
      <X />
    </Button>
  </div>
</template>
