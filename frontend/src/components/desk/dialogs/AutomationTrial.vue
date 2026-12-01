<script setup lang="ts">
/**
 * Trial run of an automation: run it on a chosen document and see what each
 * step would do - its result, the fields it changes, what it would send.
 * Nothing is kept: the server rolls the whole run back
 * (grunt.automation.api.trial_run).
 *
 * Opened from the Automation form: grunt.open_dialog('grunt/AutomationTrial',
 * { props: { automation, doctype } }) - no doctype for a scheduled one.
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FlaskConical } from '@lucide/vue'
import type { DocField } from '@/types'
import api from '@/core/api/client'
import { getAsyncFieldComponent } from '@/core/fieldRegistry'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'

interface Effect {
  kind: string
  text: string
  body?: string
  status?: string
  reason?: string | null
}

interface StepRow {
  step_type: string
  label?: string | null
  title?: string
  status: string
  message?: string
  output?: unknown
  changes?: { field: string; before: unknown; after: unknown }[]
  effects?: Effect[]
}

interface Report {
  automation: string
  doctype: string | null
  doc_name: string | null
  run_as: string
  condition: { holds: boolean; error: string | null }
  steps: StepRow[]
  status: string | null
  error: string | null
}

const props = defineProps<{ automation: string; doctype?: string | null }>()
defineEmits<{ close: [result?: unknown] }>()
const { t } = useI18n()

const docName = ref<string | null>(null)
const running = ref(false)
const report = ref<Report | null>(null)
const failure = ref<string | null>(null)

const docField = computed<DocField>(
  () => ({ fieldname: 'doc_name', label: t('Document'), fieldtype: 'Link', options: props.doctype }) as DocField,
)
const canRun = computed(() => !running.value && (!props.doctype || !!docName.value))

// A report is about the document it ran on: another one chosen - it goes, and
// an answer still on its way for the old one is dropped (see `asked`).
let asked = 0
watch(docName, () => {
  asked++
  report.value = null
  failure.value = null
  running.value = false
})

const BADGE: Record<string, 'default' | 'secondary' | 'destructive' | 'outline'> = {
  Success: 'default',
  'Partially failed': 'destructive',
  Failed: 'destructive',
  Skipped: 'secondary',
}

function shown(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

async function run() {
  const ticket = ++asked
  running.value = true
  failure.value = null
  report.value = null
  try {
    const { data } = await api.post('/api/v1/method/grunt.automation.api.trial_run', {
      automation: props.automation,
      doc_name: props.doctype ? docName.value : null,
    })
    if (ticket === asked) report.value = data.data
  } catch (e: unknown) {
    const err = e as { message?: string; response?: { data?: { error?: { message?: string }; detail?: string } } }
    if (ticket === asked)
      failure.value = err?.response?.data?.error?.message || err?.response?.data?.detail || err?.message || t('Error')
  } finally {
    if (ticket === asked) running.value = false
  }
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <p class="text-muted-foreground">
      {{ t('The steps run for real and are then rolled back: nothing is saved, nothing is sent. A wait does not wait.') }}
    </p>

    <div class="flex items-end gap-2">
      <div v-if="doctype" class="flex-1">
        <component
          :is="getAsyncFieldComponent('Link')"
          :field="docField"
          :model-value="docName"
          @update:model-value="docName = ($event as string | null) || null"
        />
      </div>
      <Button :disabled="!canRun" @click="run">
        <Spinner v-if="running" />
        <FlaskConical v-else />
        {{ t('Run the trial') }}
      </Button>
    </div>

    <Alert v-if="failure" variant="destructive">
      <AlertDescription>{{ failure }}</AlertDescription>
    </Alert>

    <template v-if="report">
      <Alert v-if="report.condition.error" variant="destructive">
        <AlertTitle>{{ t('The condition is broken') }}</AlertTitle>
        <AlertDescription>{{ report.condition.error }}</AlertDescription>
      </Alert>
      <Alert v-else-if="!report.condition.holds">
        <AlertTitle>{{ t('The condition does not hold for this document') }}</AlertTitle>
        <AlertDescription>{{ t('A real run would not start; the trial ran the steps anyway.') }}</AlertDescription>
      </Alert>
      <Alert v-if="report.error" variant="destructive">
        <AlertDescription>{{ report.error }}</AlertDescription>
      </Alert>

      <div class="text-muted-foreground flex flex-wrap items-center gap-2 text-sm">
        <Badge v-if="report.status" :variant="BADGE[report.status] ?? 'outline'">{{ t(report.status) }}</Badge>
        <span>{{ t('Runs as') }}: {{ report.run_as || '—' }}</span>
      </div>

      <ol class="flex max-h-[60vh] flex-col gap-3 overflow-auto">
        <li v-for="(step, i) in report.steps" :key="i" class="rounded-md border p-3">
          <div class="flex items-center gap-2">
            <span class="text-muted-foreground">{{ i + 1 }}.</span>
            <span class="font-medium">{{ step.title || step.label || step.step_type }}</span>
            <Badge :variant="BADGE[step.status] ?? 'outline'">{{ t(step.status) }}</Badge>
          </div>
          <p v-if="step.message" class="mt-1 text-sm">{{ step.message }}</p>

          <ul v-if="step.changes?.length" class="mt-2 text-sm">
            <li v-for="c in step.changes" :key="c.field">
              <code>{{ c.field }}</code>: {{ shown(c.before) }} → {{ shown(c.after) }}
            </li>
          </ul>

          <ul v-if="step.effects?.length" class="mt-2 text-sm">
            <li v-for="(e, j) in step.effects" :key="j">
              {{ t('Would send') }}: {{ e.text }}
              <span v-if="e.status" class="text-muted-foreground">({{ t(e.status) }}<template v-if="e.reason">: {{ e.reason }}</template>)</span>
              <details v-if="e.body" class="mt-1">
                <summary class="text-muted-foreground cursor-pointer text-xs">{{ t('Body') }}</summary>
                <pre class="text-xs whitespace-pre-wrap">{{ e.body }}</pre>
              </details>
            </li>
          </ul>

          <details v-if="step.output !== undefined && step.output !== null" class="mt-2">
            <summary class="text-muted-foreground cursor-pointer text-xs">{{ t('Output') }}</summary>
            <pre class="text-xs whitespace-pre-wrap">{{ JSON.stringify(step.output, null, 2) }}</pre>
          </details>
        </li>
      </ol>
    </template>
  </div>
</template>
