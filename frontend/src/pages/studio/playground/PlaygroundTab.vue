<script setup lang="ts">
/**
 * DocType playground - the "Playground" tab of the DocType form (#322).
 *
 * Fill in the DocType's form and see the document the server would make of it,
 * run a list request with filters (the trial document among the rows) and read
 * the REST calls they stand for. Nothing is kept: the server rolls it all back
 * (grunt.api.v1.meta.try_doctype). It works with the saved DocType.
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FlaskConical, ListFilter, RotateCcw } from '@lucide/vue'
import api from '@/core/api/client'
import { useDocTypeStore } from '@/stores/doctype'
import type { DocType } from '@/types'
import FormRenderer from '@/core/renderer/FormRenderer.vue'
import DocFiltersEditor from '@/components/dashboard/sections/DocFiltersEditor.vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Spinner } from '@/components/ui/spinner'
import {
  CodeBlock,
  CodeBlockContent,
  CodeBlockCopyButton,
  CodeBlockHeader,
  CodeBlockTitle,
} from '@/components/ui/code-block'
import { asCurl, createCall, listCall, type ListQuery, type RestCall } from './restCalls'

interface Refusal {
  status: number
  code: string | null
  message: string
  details: unknown[]
  fields: Record<string, string>
}

interface Effect {
  kind: string
  text: string
  body?: string
  status?: string
  reason?: string | null
}

interface Report {
  created: { doc?: Record<string, unknown>; error?: Refusal } | null
  list: { result?: { data: unknown[]; meta: Record<string, unknown> }; ignored?: string[]; error?: Refusal } | null
  effects: Effect[]
}

const props = defineProps<{
  doctype: DocType
  modelValue: Record<string, any>
}>()

const { t } = useI18n()
const store = useDocTypeStore()

const name = computed(() => String(props.modelValue.name || ''))
const target = ref<DocType | null>(null)
const loadError = ref<string | null>(null)

const doc = ref<Record<string, unknown>>({})
const formTab = ref('')
const filters = ref<Record<string, unknown> | null>(null)
const fieldsText = ref('')
const limit = ref(20)
const withDoc = ref(true)

const running = ref(false)
const failure = ref<string | null>(null)
const report = ref<Report | null>(null)
const calls = ref<RestCall[]>([])

const fieldErrors = computed(() => report.value?.created?.error?.fields ?? {})
const query = computed<ListQuery>(() => ({
  filters: filters.value,
  fields: fieldsText.value.split(',').map((s) => s.trim()).filter(Boolean),
  limit: limit.value || 20,
}))

// The saved definition: the cached schema may predate the last save.
async function load() {
  loadError.value = null
  target.value = null
  if (!name.value) return
  try {
    store.invalidate(name.value)
    target.value = await store.get(name.value)
  } catch {
    loadError.value = t('Load error')
  }
}

onMounted(load)
watch(() => props.modelValue.modified_at, load)

function reset() {
  doc.value = {}
  report.value = null
  failure.value = null
  calls.value = []
}

async function run(create: boolean, list: boolean) {
  running.value = true
  failure.value = null
  report.value = null
  const sent: RestCall[] = []
  if (create) sent.push(createCall(name.value, doc.value))
  if (list) sent.push(listCall(name.value, query.value))
  try {
    const { data } = await api.post('/api/v1/method/grunt.api.v1.meta.try_doctype', {
      doctype: name.value,
      doc: create ? doc.value : null,
      query: list ? query.value : null,
    })
    report.value = data.data
    calls.value = sent
  } catch (e: unknown) {
    const err = e as { message?: string; response?: { data?: { error?: { message?: string }; detail?: string } } }
    failure.value = err?.response?.data?.error?.message || err?.response?.data?.detail || err?.message || t('Error')
  } finally {
    running.value = false
  }
}

const origin = window.location.origin
const json = (value: unknown) => JSON.stringify(value, null, 2)
</script>

<template>
  <div class="flex flex-col gap-4">
    <p class="text-muted-foreground">
      {{ t('Try the saved DocType out: the server creates the document and runs the list request for real, as you, and then rolls everything back - nothing is saved, nothing is sent.') }}
    </p>

    <Alert v-if="!modelValue.created_at">
      <AlertDescription>{{ t('Save the DocType to try it out.') }}</AlertDescription>
    </Alert>
    <Alert v-else-if="loadError" variant="destructive">
      <AlertDescription>{{ loadError }}</AlertDescription>
    </Alert>
    <div v-else-if="!target" class="flex justify-center py-8"><Spinner /></div>

    <div v-else class="grid gap-6 xl:grid-cols-2">
      <section class="flex min-w-0 flex-col gap-3">
        <h3 class="font-medium">{{ t('Document') }}</h3>
        <div class="rounded-md border p-4">
          <FormRenderer v-model="doc" v-model:active-tab="formTab" :doctype="target" :errors="fieldErrors" />
        </div>
        <div class="flex flex-wrap gap-2">
          <Button :disabled="running" @click="run(true, false)">
            <Spinner v-if="running" />
            <FlaskConical v-else />
            {{ t('Try to create') }}
          </Button>
          <Button variant="outline" :disabled="running" @click="reset">
            <RotateCcw /> {{ t('Clear') }}
          </Button>
        </div>
      </section>

      <section class="flex min-w-0 flex-col gap-3">
        <h3 class="font-medium">{{ t('List request') }}</h3>
        <DocFiltersEditor v-model="filters" :dt="target" />
        <div class="grid gap-3 sm:grid-cols-[1fr_8rem]">
          <div class="flex flex-col gap-1.5">
            <Label for="playground-fields">{{ t('Fields') }}</Label>
            <Input id="playground-fields" v-model="fieldsText" placeholder="name, title" />
          </div>
          <div class="flex flex-col gap-1.5">
            <Label for="playground-limit">{{ t('Limit') }}</Label>
            <Input id="playground-limit" v-model.number="limit" type="number" min="1" max="100" />
          </div>
        </div>
        <Label class="font-normal">
          <Checkbox v-model="withDoc" />
          {{ t('Create the document from the form first') }}
        </Label>
        <div>
          <Button variant="secondary" :disabled="running" @click="run(withDoc, true)">
            <Spinner v-if="running" />
            <ListFilter v-else />
            {{ t('Run the request') }}
          </Button>
        </div>
      </section>
    </div>

    <Alert v-if="failure" variant="destructive">
      <AlertDescription>{{ failure }}</AlertDescription>
    </Alert>

    <template v-if="report">
      <Alert v-if="report.created?.error" variant="destructive">
        <AlertTitle>{{ t('The server refused the document') }} ({{ report.created.error.status }})</AlertTitle>
        <AlertDescription>
          <ul>
            <li v-for="(line, i) in report.created.error.details.length ? report.created.error.details : [report.created.error.message]" :key="i">
              {{ line }}
            </li>
          </ul>
        </AlertDescription>
      </Alert>
      <Alert v-if="report.list?.error" variant="destructive">
        <AlertTitle>{{ t('The server refused the request') }} ({{ report.list.error.status }})</AlertTitle>
        <AlertDescription>{{ report.list.error.message }}</AlertDescription>
      </Alert>
      <Alert v-if="report.list?.ignored?.length">
        <AlertTitle>{{ t('Filters on no field of the DocType are skipped') }}</AlertTitle>
        <AlertDescription>{{ report.list.ignored.join(', ') }}</AlertDescription>
      </Alert>

      <div v-if="report.effects.length" class="rounded-md border p-3">
        <p class="font-medium">{{ t('Would send') }}</p>
        <ul class="mt-1 text-sm">
          <li v-for="(e, i) in report.effects" :key="i">
            {{ e.text }}
            <span v-if="e.status" class="text-muted-foreground">({{ t(e.status) }}<template v-if="e.reason">: {{ e.reason }}</template>)</span>
          </li>
        </ul>
      </div>

      <div class="grid gap-4 xl:grid-cols-2">
        <CodeBlock v-if="report.created?.doc" size="sm">
          <CodeBlockHeader>
            <CodeBlockTitle>{{ t('Created document') }}</CodeBlockTitle>
            <CodeBlockCopyButton :value="json(report.created.doc)" size="icon-sm" :aria-label="t('Copy')" />
          </CodeBlockHeader>
          <CodeBlockContent class="max-h-[28rem] overflow-auto">{{ json(report.created.doc) }}</CodeBlockContent>
        </CodeBlock>
        <CodeBlock v-if="report.list?.result" size="sm">
          <CodeBlockHeader>
            <CodeBlockTitle>{{ t('List') }} · {{ report.list.result.meta.total }}</CodeBlockTitle>
            <CodeBlockCopyButton :value="json(report.list.result)" size="icon-sm" :aria-label="t('Copy')" />
          </CodeBlockHeader>
          <CodeBlockContent class="max-h-[28rem] overflow-auto">{{ json(report.list.result) }}</CodeBlockContent>
        </CodeBlock>
      </div>

      <section v-if="calls.length" class="flex flex-col gap-2">
        <h3 class="font-medium">{{ t('REST API') }}</h3>
        <CodeBlock v-for="(call, i) in calls" :key="i" size="sm">
          <CodeBlockHeader>
            <CodeBlockTitle>{{ call.method }} {{ call.url }}</CodeBlockTitle>
            <CodeBlockCopyButton :value="asCurl(call, origin)" size="icon-sm" :aria-label="t('Copy')" />
          </CodeBlockHeader>
          <CodeBlockContent wrap>{{ asCurl(call, origin) }}</CodeBlockContent>
        </CodeBlock>
      </section>
    </template>
  </div>
</template>
