<script setup lang="ts">
// An automation step's parameters (AutomationStep.params), edited by the
// schema its step type declares on the server (grunt.automation.api.step_types).
// The automation being edited (PARENT_DOC) gives the document type the
// parameters' field lists come from.
import { computed, inject, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { AlertCircle, Plus, X } from '@lucide/vue'
import type { BaseFieldProps, DocField } from '@/types'
import api from '@/core/api/client'
import { metaApi } from '@/core/api/meta'
import { getAsyncFieldComponent } from '@/core/fieldRegistry'
import { PARENT_DOC } from '@/components/fields/Table/parentDoc'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import {
  type ActionSpec, type FieldChoice, type ParamSpec, type Params, type StepSpec,
  asFieldValues, fieldChoices, isVisible, nextFreeField, parseParams, renameField, withParam,
} from './params'

// Shown as data - in a template or a translation the braces would be syntax.
const JINJA_EXAMPLE = '{{ doc.field }}, {{ before.field }}, {{ steps[1].name }}'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()
const { t } = useI18n()

const parentDoc = inject(PARENT_DOC, undefined)
const readonly = computed(() => !!props.disabled || !!props.field.read_only)
const params = computed<Params>(() => parseParams(props.modelValue))

// A scheduled automation has no document type.
const doctype = computed(() => {
  const parent = parentDoc?.value
  return parent?.trigger === 'Schedule' ? '' : String(parent?.ref_doctype ?? '')
})

// Step types and fields - loaded once per DocType for every row of the table.
const stepCache = new Map<string, Promise<{ steps: StepSpec[], actions: ActionSpec[] }>>()
const fieldCache = new Map<string, Promise<FieldChoice[]>>()

function loadSteps(dt: string) {
  if (!stepCache.has(dt)) {
    stepCache.set(dt, api.get('/api/v1/method/grunt.automation.api.step_types', {
      params: dt ? { doctype: dt } : {},
    }).then((r) => r.data.data))
  }
  return stepCache.get(dt)!
}

function loadFields(dt: string): Promise<FieldChoice[]> {
  if (!dt) return Promise.resolve([])
  if (!fieldCache.has(dt)) {
    fieldCache.set(dt, metaApi.get(dt).then((m) => (m.fields ?? []) as FieldChoice[]).catch(() => []))
  }
  return fieldCache.get(dt)!
}

const steps = ref<StepSpec[]>([])
const actions = ref<ActionSpec[]>([])
const loadError = ref('')
watch(doctype, async (dt) => {
  loadError.value = ''
  try {
    const data = await loadSteps(dt)
    steps.value = data.steps
    actions.value = data.actions
  } catch {
    stepCache.delete(dt)
    loadError.value = t('Failed to load the steps')
  }
}, { immediate: true })

const spec = computed(() => steps.value.find((s) => s.key === props.doc?.step_type))
const visible = computed(() => (spec.value?.params ?? []).filter((p) => isVisible(p, params.value)))

// Fields of each DocType a param needs: the automation's, or another param's.
const fields = ref<Record<string, FieldChoice[]>>({})
function targetOf(p: ParamSpec): string {
  return p.doctype_param ? String(params.value[p.doctype_param] ?? '') : doctype.value
}
watch(
  () => visible.value.filter((p) => p.control === 'field' || p.control === 'field_values').map(targetOf),
  async (targets) => {
    for (const dt of new Set(targets)) {
      if (dt && !fields.value[dt]) fields.value = { ...fields.value, [dt]: await loadFields(dt) }
    }
  },
  { immediate: true },
)
function choicesFor(p: ParamSpec): FieldChoice[] {
  return fieldChoices(fields.value[targetOf(p)], p.fieldtypes)
}

function set(name: string, value: unknown) {
  const next = withParam(params.value, name, value)
  emit('update:modelValue', Object.keys(next).length ? next : null)
}

function editorField(p: ParamSpec): DocField {
  return {
    fieldname: `param_${p.fieldname}`,
    label: p.label ?? p.fieldname,
    fieldtype: p.fieldtype,
    options: p.options ?? undefined,
    link_filters: p.link_filters ? JSON.stringify(p.link_filters) : undefined,
    translatable: (p as { translatable?: boolean }).translatable,
  } as DocField
}

function fieldLabel(f: FieldChoice): string {
  return `${t(f.label || f.fieldname)} (${f.fieldname})`
}

// "Change fields" / "Create a document": {field: value} pairs.
function pairs(p: ParamSpec) {
  return Object.entries(asFieldValues(params.value[p.fieldname]))
}
function setPairs(p: ParamSpec, values: Record<string, unknown>) {
  set(p.fieldname, Object.keys(values).length ? values : null)
}
function addPair(p: ParamSpec) {
  const values = asFieldValues(params.value[p.fieldname])
  const free = nextFreeField(values, choicesFor(p))
  if (free) setPairs(p, { ...values, [free]: '' })
}
function removePair(p: ParamSpec, name: string) {
  const values = { ...asFieldValues(params.value[p.fieldname]) }
  delete values[name]
  setPairs(p, values)
}

// "Run a document action": the chosen action's own arguments.
const chosenAction = computed(() => actions.value.find((a) => a.key === params.value.action))
function setArg(name: string, value: unknown) {
  set('args', withParam(asFieldValues(params.value.args), name, value))
}
</script>

<template>
  <div class="space-y-3">
    <div v-if="loadError" role="alert" class="flex items-center gap-2 text-destructive text-sm">
      <AlertCircle class="size-4 shrink-0" />
      {{ loadError }}
    </div>
    <div v-else-if="!doc?.step_type" class="text-muted-foreground text-sm">
      {{ t('Choose the step first') }}
    </div>
    <div v-else-if="!spec" class="text-muted-foreground text-sm">
      {{ t('This step does not fit the automation’s document type') }}
    </div>

    <template v-else>
      <p v-if="spec.description" class="text-muted-foreground text-xs">{{ spec.description }}</p>

      <div v-for="p in visible" :key="p.fieldname" class="space-y-1.5">
        <div class="text-sm font-medium">
          {{ p.label }}<span v-if="p.required" class="text-destructive"> *</span>
        </div>

        <!-- A field of the document -->
        <NativeSelect
          v-if="p.control === 'field'"
          :model-value="String(params[p.fieldname] ?? '')"
          :disabled="readonly"
          :aria-label="p.label"
          @update:model-value="set(p.fieldname, $event)"
        >
          <NativeSelectOption value="">—</NativeSelectOption>
          <NativeSelectOption v-for="f in choicesFor(p)" :key="f.fieldname" :value="f.fieldname">
            {{ fieldLabel(f) }}
          </NativeSelectOption>
        </NativeSelect>

        <!-- {field: value} pairs -->
        <div v-else-if="p.control === 'field_values'" class="space-y-2">
          <div v-if="p.doctype_param && !params[p.doctype_param]" class="text-muted-foreground text-xs">
            {{ t('Choose the document type first') }}
          </div>
          <div v-for="[name, value] in pairs(p)" :key="name" class="flex items-center gap-2">
            <NativeSelect
              :model-value="name"
              :disabled="readonly"
              class="w-56 shrink-0"
              :aria-label="t('Field')"
              @update:model-value="setPairs(p, renameField(asFieldValues(params[p.fieldname]), name, String($event)))"
            >
              <NativeSelectOption v-for="f in choicesFor(p)" :key="f.fieldname" :value="f.fieldname">
                {{ fieldLabel(f) }}
              </NativeSelectOption>
            </NativeSelect>
            <Input
              :model-value="value == null ? '' : String(value)"
              :disabled="readonly"
              class="font-mono text-xs"
              :aria-label="t('Value')"
              @update:model-value="setPairs(p, { ...asFieldValues(params[p.fieldname]), [name]: $event })"
            />
            <Button
              v-if="!readonly"
              variant="ghost"
              size="icon-sm"
              :aria-label="t('Remove')"
              @click="removePair(p, name)"
            >
              <X />
            </Button>
          </div>
          <Button
            v-if="!readonly && targetOf(p)"
            variant="outline"
            size="sm"
            :disabled="!nextFreeField(asFieldValues(params[p.fieldname]), choicesFor(p))"
            @click="addPair(p)"
          >
            <Plus /> {{ t('Add a field') }}
          </Button>
        </div>

        <!-- A document action -->
        <NativeSelect
          v-else-if="p.control === 'doc_action'"
          :model-value="String(params[p.fieldname] ?? '')"
          :disabled="readonly"
          :aria-label="p.label"
          @update:model-value="set(p.fieldname, $event)"
        >
          <NativeSelectOption value="">—</NativeSelectOption>
          <NativeSelectOption v-for="a in actions" :key="a.key" :value="a.key">
            {{ a.label }} ({{ a.key }})
          </NativeSelectOption>
        </NativeSelect>

        <!-- The chosen action's arguments -->
        <div v-else-if="p.control === 'action_args'" class="space-y-2">
          <div v-if="!chosenAction?.fields.length" class="text-muted-foreground text-xs">
            {{ t('The action takes no arguments') }}
          </div>
          <div v-for="f in chosenAction?.fields ?? []" :key="f.fieldname" class="space-y-1">
            <div class="text-xs">{{ t(f.label ?? f.fieldname) }}</div>
            <component
              :is="getAsyncFieldComponent(f.fieldtype)"
              :field="editorField(f)"
              :model-value="asFieldValues(params.args)[f.fieldname] ?? null"
              :disabled="readonly"
              @update:model-value="setArg(f.fieldname, $event)"
            />
          </div>
        </div>

        <!-- Any other: the field type's own editor -->
        <component
          :is="getAsyncFieldComponent(p.fieldtype)"
          v-else
          :field="editorField(p)"
          :model-value="params[p.fieldname] ?? p.default ?? null"
          :disabled="readonly"
          @update:model-value="set(p.fieldname, $event)"
        />

        <p v-if="p.description" class="text-muted-foreground text-xs">{{ p.description }}</p>
        <p v-if="p.templatable" class="text-muted-foreground text-xs">
          {{ t('Jinja templates, e.g.') }} <code>{{ JINJA_EXAMPLE }}</code>
        </p>
      </div>
    </template>
  </div>
</template>
