<script setup lang="ts">
/**
 * Changes integrations propose for this document (ChangeSuggestion): accept
 * (an ordinary save as the user, the source on the version), reject, or - for a
 * group with a value the source doesn't know - fill the form and finish by hand.
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowRight, GitPullRequestArrow, Info, X } from '@lucide/vue'
import { toast } from '@/core/composables/useToast'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { suggestionsApi, type ChangeSuggestion } from '@/core/api/suggestions'

const props = defineProps<{
  doctype: string
  docId: string
  /** Changes to reload (the document was saved or changed elsewhere). */
  refreshKey?: string | number
  /** The document as the form holds it: "current" shows its live values. */
  document?: Record<string, unknown>
  /** The form has unsaved edits: accepting saves the document, so not now. */
  dirty?: boolean
}>()

const emit = defineEmits<{
  /** Something was accepted or rejected - reload the document. */
  applied: []
  /** Put these values into the form without saving. */
  fill: [values: Record<string, unknown>]
  /** The open suggestions, after every load (for the field marks). */
  loaded: [rows: ChangeSuggestion[]]
}>()

const { t } = useI18n()
const rows = ref<ChangeSuggestion[]>([])
const busy = ref(false)
let request = 0

async function load() {
  const mine = ++request
  rows.value = []
  try {
    const result = await suggestionsApi.listFor(props.doctype, props.docId)
    if (mine === request) {
      rows.value = result
      emit('loaded', result)
    }
  } catch {
    // No right to read them, or no such document yet - nothing to show.
    if (mine === request) emit('loaded', [])
  }
}

watch(() => [props.doctype, props.docId, props.refreshKey], load, { immediate: true })

/** A value of the group the source doesn't know: the person completes it. */
function incomplete(s: ChangeSuggestion): boolean {
  return s.fields.length > 1 && s.fields.some((f) => s.proposed_value?.[f] == null)
}

const complete = computed(() => rows.value.filter((s) => s.kind === 'Update' && !incomplete(s)))
const sourceTitle = (s: ChangeSuggestion) => s.source_title || s.source
const sources = computed(() => [...new Set(rows.value.map(sourceTitle))].join(', '))

function current(s: ChangeSuggestion, f: string): unknown {
  return props.document && f in props.document ? props.document[f] : s.current_value?.[f]
}

function show(value: unknown): string {
  return value == null || value === '' ? '—' : String(value)
}

async function run(action: () => Promise<unknown>) {
  busy.value = true
  try {
    await action()
    emit('applied')
    await load()
  } catch (e) {
    const err = e as { response?: { data?: { detail?: string } }; message?: string }
    toast.error(err.response?.data?.detail || err.message || t('Error'))
  } finally {
    busy.value = false
  }
}

function accept(names: string[]) {
  if (props.dirty) {
    toast.warning(t('Save or discard your changes in the form first'))
    return
  }
  return run(async () => {
    const result = await suggestionsApi.accept(names)
    for (const message of Object.values(result.errors)) toast.error(message)
    if (result.stale.length) toast.warning(t('The document had changed since the suggestion was made'))
  })
}

function reject(names: string[]) {
  return run(async () => {
    if (!(await suggestionsApi.reject(names))) {
      throw new Error(t('Could not reject: you may not change this document, or the suggestion is closed'))
    }
  })
}

function fill(s: ChangeSuggestion) {
  const values = Object.fromEntries(
    Object.entries(s.proposed_value ?? {}).filter(([, v]) => v != null),
  )
  emit('fill', values)
}
</script>

<template>
  <div v-if="rows.length" class="bg-card border border-border rounded-md shadow-sm p-3 sm:p-4 flex flex-col gap-2">
    <div class="flex items-center gap-2">
      <GitPullRequestArrow class="size-4 text-muted-foreground" />
      <span class="flex-1 text-sm font-medium">
        {{ t('Suggested changes from {source}', { source: sources }) }}
        <span class="text-muted-foreground">({{ rows.length }})</span>
      </span>
      <Button v-if="complete.length > 1" size="sm" :disabled="busy" @click="accept(complete.map((s) => s.name))">
        {{ t('Accept all') }}
      </Button>
    </div>

    <div
      v-for="s in rows"
      :key="s.name"
      :data-suggestion="s.name"
      class="flex flex-wrap items-start gap-2 border-t border-border pt-2 text-sm"
    >
      <div class="flex-1 min-w-0 flex flex-col gap-1">
        <template v-if="s.kind === 'Note'">
          <div class="flex items-start gap-2">
            <Info class="size-4 shrink-0 text-muted-foreground mt-0.5" />
            <span class="whitespace-pre-line">{{ s.note }}</span>
          </div>
        </template>
        <template v-else>
          <div v-for="f in s.fields" :key="f" class="flex flex-wrap items-center gap-1.5">
            <span class="text-muted-foreground">{{ t(s.labels[f] || f) }}</span>
            <span class="line-through text-muted-foreground">{{ show(current(s, f)) }}</span>
            <ArrowRight class="size-3.5 text-muted-foreground" />
            <span class="font-medium">{{ show(s.proposed_value?.[f]) }}</span>
          </div>
          <span v-if="s.note" class="text-muted-foreground whitespace-pre-line">{{ s.note }}</span>
        </template>
        <Badge v-if="sources.includes(',')" variant="secondary" class="w-fit">{{ sourceTitle(s) }}</Badge>
      </div>

      <div class="flex items-center gap-1">
        <template v-if="s.kind === 'Note'">
          <Button size="sm" variant="outline" :disabled="busy" @click="reject([s.name])">{{ t('Got it') }}</Button>
        </template>
        <template v-else>
          <Button v-if="incomplete(s)" size="sm" variant="outline" :disabled="busy" @click="fill(s)">
            {{ t('Fill in the form') }}
          </Button>
          <Button v-else size="sm" :disabled="busy" @click="accept([s.name])">{{ t('Accept') }}</Button>
          <Button size="icon-sm" variant="ghost" :aria-label="t('Reject')" :disabled="busy" @click="reject([s.name])">
            <X />
          </Button>
        </template>
      </div>
    </div>
  </div>
</template>
