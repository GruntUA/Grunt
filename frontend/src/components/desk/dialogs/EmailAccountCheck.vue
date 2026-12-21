<script setup lang="ts">
/**
 * Step-by-step check of an email account: address lookup, connection,
 * encryption, sign-in and folders of its SMTP and IMAP servers, each with the
 * server's reply (grunt.api.v1.email.check_email_account). Nothing is sent or
 * read; secrets are masked by the server.
 *
 * Opened from the EmailAccount form: grunt.open_dialog('grunt/EmailAccountCheck',
 * { props: { values, accountId } }) - the form's values, saved or not.
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { CircleCheck, CircleX, RefreshCw } from '@lucide/vue'
import { call } from '@/core/api/call'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'

interface Step {
  service: 'smtp' | 'imap'
  step: string
  ok: boolean
  detail: string
}

const props = defineProps<{ values: Record<string, unknown>; accountId?: string | null }>()
defineEmits<{ close: [result?: unknown] }>()
const { t } = useI18n()

const steps = ref<Step[]>([])
const running = ref(false)
const failure = ref<string | null>(null)

const STEP_LABELS = computed<Record<string, string>>(() => ({
  dns: t('Address lookup'),
  connect: t('Connection'),
  tls: t('Encryption'),
  auth: t('Sign-in'),
  folder: t('Folder'),
}))
const SERVICES = computed(() => [
  { key: 'smtp', label: t('Outgoing mail (SMTP)') },
  { key: 'imap', label: t('Incoming mail (IMAP)') },
])
const groups = computed(() =>
  SERVICES.value
    .map(s => ({ ...s, steps: steps.value.filter(step => step.service === s.key) }))
    .filter(g => g.steps.length),
)

async function run() {
  running.value = true
  failure.value = null
  steps.value = []
  try {
    steps.value = await call('grunt.api.v1.email.check_email_account', {
      values: props.values,
      account_id: props.accountId || null,
    })
  } catch (e: unknown) {
    const err = e as { message?: string; response?: { data?: { error?: { message?: string } } } }
    failure.value = err?.response?.data?.error?.message || err?.message || t('Error')
  } finally {
    running.value = false
  }
}

onMounted(run)
</script>

<template>
  <div class="flex flex-col gap-4">
    <p class="text-muted-foreground">
      {{ t('Signs in to the mail servers with the values in the form. Nothing is sent or read.') }}
    </p>

    <div v-if="running" class="text-muted-foreground flex items-center gap-2">
      <Spinner /> {{ t('Checking the connection…') }}
    </div>

    <Alert v-if="failure" variant="destructive">
      <AlertDescription>{{ failure }}</AlertDescription>
    </Alert>

    <section v-for="group in groups" :key="group.key" class="flex flex-col gap-2">
      <h3 class="font-medium">{{ group.label }}</h3>
      <ol class="flex flex-col gap-1.5">
        <li v-for="(step, i) in group.steps" :key="i" class="flex items-start gap-2 text-sm">
          <CircleCheck v-if="step.ok" class="mt-0.5 size-4 shrink-0 text-green-600" />
          <CircleX v-else class="text-destructive mt-0.5 size-4 shrink-0" />
          <span class="w-36 shrink-0">{{ STEP_LABELS[step.step] ?? step.step }}</span>
          <code class="text-muted-foreground min-w-0 text-xs break-all whitespace-pre-wrap">{{ step.detail || '—' }}</code>
        </li>
      </ol>
    </section>

    <div class="flex justify-end">
      <Button variant="outline" :disabled="running" @click="run">
        <RefreshCw /> {{ t('Check again') }}
      </Button>
    </div>
  </div>
</template>
