<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, inject, ref, useId } from 'vue'
import { hasOwnLabel as drawsLabel, resolveFieldComponent } from '@/core/fieldAppearances'
import { getFieldDef } from '@/core/fieldRegistry'
import { useDevMode } from '@/core/composables/useDevMode'
import { validateFieldValue } from '@/core/validators'
import { evalDependsOn } from '@/core/dependsOn'
import { FORM_ERRORS } from './formErrors'
import type { DocField } from '@/types'
import { Label } from '@/components/ui/label'
import { CircleHelp } from '@lucide/vue'

const { t } = useI18n()

const { isDev, altPressed } = useDevMode()

const props = defineProps<{
  field: DocField
  modelValue: unknown
  disabled?: boolean
  error?: string
  docValues?: Record<string, unknown>
}>()

const emit = defineEmits<{
  'update:modelValue': [value: unknown]
  'create-new': [doctype: string, preset: string, fieldname: string]
  'table-selection-change': [fieldname: string, rowNames: string[]]
}>()

const isVisible = computed(() => {
  if (props.field.hidden) return false
  return evalDependsOn(props.field.depends_on, props.docValues ?? {})
})

const validatorError = computed(() => {
  if (!props.field.validator) return null
  return validateFieldValue(props.field.validator, props.modelValue)
})

// Fallback to the form-wide error map (used for nested sub-form fields, which
// aren't passed an explicit `error` prop by their container).
const formErrors = inject(FORM_ERRORS, null)
const injectedError = computed(() =>
  formErrors ? formErrors.errors.value[formErrors.prefix + props.field.fieldname] : undefined,
)

const displayError = computed(() => props.error || injectedError.value || validatorError.value || null)

const component = computed(() => resolveFieldComponent(props.field))
const fieldDef = computed(() => getFieldDef(props.field.fieldtype))

// Only wire the events a field type declares in its manifest (`emits`) - a
// listener on every field type makes Vue warn about an extraneous non-emits
// listener for the rest (worse for components whose root is a fragment, which
// can't auto-inherit fallthrough attrs at all).
const fieldListeners = computed(() => {
  const listeners: Record<string, (...args: any[]) => void> = {}
  const emits = fieldDef.value?.emits ?? []
  if (emits.includes('create-new')) {
    listeners['create-new'] = (doctype: string, preset: string) =>
      emit('create-new', doctype, preset, props.field.fieldname)
  }
  if (emits.includes('selection-change')) {
    listeners['selection-change'] = (rowNames: string[]) =>
      emit('table-selection-change', props.field.fieldname, rowNames)
  }
  return listeners
})

const hasOwnLabel = computed(() => drawsLabel(props.field))

// documentation_url: a help link next to the label - only http(s), so a
// metadata value can't smuggle in a `javascript:` URL.
const docUrl = computed(() => {
  const url = props.field.documentation_url?.trim()
  return url && /^https?:\/\//i.test(url) ? url : null
})

// A11y wiring: the label / description / error <p>s are separate siblings of
// the control, so tie them together. Fields render many different root
// elements (and several aren't a single input), so name the whole field as an
// ARIA group rather than trying to put `for`/`id` on each control.
const uid = useId()
const labelId = `${uid}-label`
const descId = `${uid}-desc`
const errId = `${uid}-err`

const describedBy = computed(() => {
  const ids: string[] = []
  if (props.field.description) ids.push(descId)
  if (displayError.value) ids.push(errId)
  return ids.length ? ids.join(' ') : undefined
})

const copied = ref(false)
let copiedTimer: ReturnType<typeof setTimeout> | undefined

async function copyFieldname() {
  try {
    await navigator.clipboard.writeText(props.field.fieldname)
    copied.value = true
    clearTimeout(copiedTimer)
    copiedTimer = setTimeout(() => (copied.value = false), 1000)
  } catch {
    /* clipboard unavailable - ignore */
  }
}
</script>

<template>
  <div v-if="isVisible" :data-fieldname="field.fieldname"
    :role="!hasOwnLabel ? 'group' : undefined"
    :aria-labelledby="!hasOwnLabel ? labelId : undefined"
    :aria-describedby="describedBy"
    class="flex flex-col gap-1.5 relative w-full p-1.5 -m-1.5 rounded-lg transition-colors"
    :class="{
      'bg-destructive/[0.03] ring-1 ring-destructive/20': displayError,
      'hover:bg-muted/30': !displayError
    }">
    <Label v-if="!hasOwnLabel" :id="labelId" class="gap-1">
      {{ field.label }}
      <span v-if="field.required" class="text-destructive" aria-hidden="true">*</span>
      <template v-else-if="field.required_on_final">
        <span class="text-muted-foreground" :title="t('Required before the final state')" aria-hidden="true">*</span>
        <span class="sr-only">{{ t('Required before the final state') }}</span>
      </template>
      <a v-if="docUrl" :href="docUrl" target="_blank" rel="noopener noreferrer"
        :title="t('Help')" :aria-label="t('Help: {label}', { label: field.label })"
        class="text-muted-foreground hover:text-foreground">
        <CircleHelp class="size-3.5" aria-hidden="true" />
      </a>
    </Label>

    <component
      :is="component"
      :field="field"
      :modelValue="modelValue"
      :disabled="disabled"
      :error="displayError"
      :doc="docValues"
      @update:modelValue="emit('update:modelValue', $event)"
      v-on="fieldListeners"
    />

    <p v-if="field.description" :id="descId" class="text-muted-foreground leading-snug whitespace-pre-line">
      {{ field.description }}
    </p>

    <p v-if="displayError" :id="errId" aria-live="polite" aria-atomic="true"
      class="text-destructive font-medium animate-in fade-in slide-in-from-top-1 duration-200">
      {{ displayError }}
    </p>

    <button v-if="isDev && altPressed" type="button" @click="copyFieldname"
      :title="t('Click to copy «{name}»', { name: field.fieldname })"
      class="absolute -top-2 right-1 z-50 rounded bg-foreground px-1.5 py-0.5 font-mono text-background select-none cursor-pointer hover:bg-foreground/80">
      {{ copied ? t('Copied') : field.fieldname }}
    </button>
  </div>
</template>
