<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { X } from '@lucide/vue'
import { SliderRange, SliderRoot, SliderThumb, SliderTrack } from 'reka-ui'
import type { BaseFieldProps } from '@/types'
import { formatValue } from '@/core/formatValue'
import { roundToPrecision } from '@/core/numbers'
import { Button } from '@/components/ui/button'
import { sliderStep } from './step'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()

// Both are set: the manifest requires them.
const min = computed(() => props.field.min_value ?? 0)
const max = computed(() => props.field.max_value ?? 100)
const value = computed(() => {
  const v = props.modelValue
  return v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v)
})
const readonly = computed(() => !!props.disabled || !!props.field.read_only)
const text = computed(() => {
  const shown = formatValue(props.field, value.value)
  return props.field.fieldtype === 'Percent' && value.value !== null ? `${shown}%` : shown
})

function move(next: number[] | undefined) {
  if (next?.length) emit('update:modelValue', roundToPrecision(next[0], props.field.precision ?? 10))
}

// With no value the thumb rests at the minimum, and choosing the minimum moves nothing.
function chooseMinimum() {
  if (value.value === null && !readonly.value) emit('update:modelValue', min.value)
}

// Only a press that began here: a text selection may end over the slider.
const pressed = ref(false)
function release() {
  if (pressed.value) chooseMinimum()
  pressed.value = false
}
</script>

<template>
  <div class="flex min-h-9 items-center gap-3">
    <!-- Not ui/slider: it gives no way to name the thumb for a screen reader, and
         an edit there is lost with the next shadcn-vue update. -->
    <SliderRoot
      data-slot="slider"
      class="relative flex w-full touch-none items-center select-none data-[disabled]:opacity-50"
      :model-value="[Math.min(Math.max(value ?? min, min), max)]"
      :min="min"
      :max="max"
      :step="sliderStep(field)"
      :disabled="readonly"
      :aria-invalid="error ? true : undefined"
      @update:model-value="move"
      @pointerdown="pressed = true"
      @pointerup="release"
      @pointercancel="pressed = false"
      @keydown.home="chooseMinimum"
    >
      <SliderTrack class="relative h-1.5 w-full grow overflow-hidden rounded-full bg-muted">
        <SliderRange class="absolute h-full bg-primary" />
      </SliderTrack>
      <SliderThumb
        :aria-label="field.label"
        :aria-valuetext="text"
        class="block size-4 shrink-0 rounded-full border border-primary bg-white shadow-sm ring-ring/50 transition-[color,box-shadow] hover:ring-4 focus-visible:ring-4 focus-visible:outline-hidden"
      />
    </SliderRoot>
    <span class="min-w-10 text-right tabular-nums" :class="value === null && 'text-muted-foreground'">{{ text }}</span>
    <Button
      v-if="value !== null && !readonly && !field.required"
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
