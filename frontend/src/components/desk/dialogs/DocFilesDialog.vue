<script setup lang="ts">
/**
 * «Files» of a document (form menu ⋯ → Files): every file attached to it -
 * uploaded through its fields or added here. Whoever may change the document
 * adds files (computer, camera, a link, their own library - QuickUploadMenu,
 * filed into My files / Attachments / <DocType> / <document>) and detaches
 * them; a file a field links is cleared in the field instead.
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { AlertCircle, File as FileIcon, Paperclip, Plus, RefreshCw, Unlink } from '@lucide/vue'
import { filesApi, type DocumentFile } from '@/core/api/files'
import { useToast } from '@/core/composables/useToast'
import { tn } from '@/plugins/i18n'
import { formatFull, formatRelative } from '@/core/datetime'
import { formatFileSize, isImageType, previewUrl } from '@/core/fileUtils'
import type { AttachmentResult } from '@/components/fields/Attach/attachment'
import QuickUploadMenu from '@/components/files/QuickUploadMenu.vue'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from '@/components/ui/empty'
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemMedia, ItemTitle } from '@/components/ui/item'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

const props = defineProps<{ doctype: string; docId: string }>()
defineEmits<{ close: [result?: unknown] }>()

const { t } = useI18n()
const toast = useToast()

const items = ref<DocumentFile[]>([])
const canAttach = ref(false)
const loading = ref(true)
/** The list couldn't be read: say so (with a retry), not «no files». */
const failed = ref(false)
const addMenu = ref<InstanceType<typeof QuickUploadMenu> | null>(null)
const busy = computed(() => !!addMenu.value?.busy)

// Only the latest answer counts: a reload started before a detach mustn't bring
// the detached file back (a detach moves the counter on too).
let loadSeq = 0

async function reload() {
  const seq = ++loadSeq
  try {
    const res = await filesApi.documentFiles(props.doctype, props.docId)
    if (seq !== loadSeq) return
    items.value = res.items
    canAttach.value = res.can_attach
    failed.value = false
  } catch {
    if (seq === loadSeq) failed.value = true
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function retry() {
  loading.value = true
  void reload()
}
onMounted(reload)

function errorText(err: unknown): string {
  const data = (err as { response?: { data?: { detail?: unknown; error?: { message?: string } } } }).response?.data
  if (typeof data?.detail === 'string') return data.detail
  return data?.error?.message || (err instanceof Error ? err.message : t('Something went wrong'))
}

/** «From my files»: the user's own library files become the document's. */
async function onPicked(results: AttachmentResult[]) {
  const failed: string[] = []
  for (const r of results) {
    const id = r.fileItem?.id
    if (!id) continue
    try {
      await filesApi.attach(id, props.doctype, props.docId)
    } catch (err) {
      failed.push(`${r.filename}: ${errorText(err)}`)
    }
  }
  if (failed.length) toast.error(failed[0], t('Not attached: {n}', { n: String(failed.length) }))
  await reload()
}

// Asked here, not with useDialog().confirm: the Grunt dialog is one, and this is in it.
// The file stays set while the dialog closes: its action closes it before its click runs.
const confirming = ref<DocumentFile | null>(null)
const confirmOpen = ref(false)

function askDetach(file: DocumentFile) {
  confirming.value = file
  confirmOpen.value = true
}

async function detach(file: DocumentFile | null) {
  confirmOpen.value = false
  if (!file) return
  try {
    await filesApi.detach(file.id)
    loadSeq++
    items.value = items.value.filter((f) => f.id !== file.id)
    // The load this made stale (a Retry) won't end the skeletons: start one that will.
    if (loading.value) void reload()
  } catch (err) {
    toast.error(errorText(err), t('Could not detach the file'))
  }
}
</script>

<template>
  <div class="flex flex-col gap-3">
    <div class="flex items-center justify-between gap-2">
      <p class="text-sm text-muted-foreground">
        {{ loading || failed ? '' : tn('{n} file', '{n} files', items.length) }}
      </p>
      <div v-if="canAttach" class="relative">
        <Button size="sm" variant="outline" :disabled="busy" @click="addMenu?.open()">
          <Spinner v-if="busy" />
          <Plus v-else />
          {{ t('Add') }}
        </Button>
        <QuickUploadMenu ref="addMenu" :doctype="doctype" :doc-id="docId" multiple library
          @uploaded="reload" @picked="onPicked" />
      </div>
    </div>

    <div v-if="loading" class="flex flex-col gap-2">
      <Skeleton v-for="i in 3" :key="i" class="h-12 w-full" />
    </div>

    <Empty v-else-if="failed" class="border border-dashed py-8">
      <EmptyHeader>
        <EmptyMedia variant="icon"><AlertCircle /></EmptyMedia>
        <EmptyTitle>{{ t('Could not load the files') }}</EmptyTitle>
      </EmptyHeader>
      <EmptyContent>
        <Button size="sm" variant="outline" @click="retry"><RefreshCw />{{ t('Retry') }}</Button>
      </EmptyContent>
    </Empty>

    <Empty v-else-if="!items.length" class="border border-dashed py-8">
      <EmptyHeader>
        <EmptyMedia variant="icon"><Paperclip /></EmptyMedia>
        <EmptyTitle>{{ t('No files yet') }}</EmptyTitle>
        <EmptyDescription>
          {{ canAttach ? t('Add a file from the computer, the camera, a link or your files.') : t('Nothing is attached to the document.') }}
        </EmptyDescription>
      </EmptyHeader>
    </Empty>

    <ItemGroup v-else class="max-h-[60vh] gap-1 overflow-y-auto">
      <Item v-for="file in items" :key="file.id" size="sm" variant="outline" class="group gap-3">
        <ItemMedia :variant="isImageType(file.content_type) || file.thumbnail_url ? 'image' : 'icon'">
          <img v-if="isImageType(file.content_type) || file.thumbnail_url" :src="previewUrl(file) ?? undefined" alt="" class="object-cover" />
          <FileIcon v-else />
        </ItemMedia>
        <ItemContent class="min-w-0">
          <ItemTitle class="w-full">
            <a :href="file.url" target="_blank" rel="noopener noreferrer" class="truncate hover:underline">
              {{ file.filename }}
            </a>
            <Badge v-if="file.in_field" variant="secondary" class="shrink-0">{{ t('In a field') }}</Badge>
          </ItemTitle>
          <ItemDescription class="truncate text-xs">
            {{ formatFileSize(file.size_bytes) }} · {{ file.uploaded_by_name }} ·
            <Tooltip>
              <TooltipTrigger as-child>
                <time :datetime="file.created_at ?? undefined">{{ formatRelative(file.created_at) }}</time>
              </TooltipTrigger>
              <TooltipContent>{{ formatFull(file.created_at) }}</TooltipContent>
            </Tooltip>
          </ItemDescription>
        </ItemContent>
        <ItemActions v-if="canAttach && !file.in_field">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button variant="ghost" size="icon-sm" :aria-label="t('Detach')"
                class="text-muted-foreground opacity-0 group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
                @click="askDetach(file)">
                <Unlink />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{{ t('Detach from the document') }}</TooltipContent>
          </Tooltip>
        </ItemActions>
      </Item>
    </ItemGroup>

    <AlertDialog v-model:open="confirmOpen">
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{{ t('Detach the file?') }}</AlertDialogTitle>
          <AlertDialogDescription>
            {{ t('“{name}” will no longer belong to the document. The file stays in the folder of whoever uploaded it.', { name: confirming?.filename ?? '' }) }}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{{ t('Cancel') }}</AlertDialogCancel>
          <AlertDialogAction @click="detach(confirming)">{{ t('Detach') }}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </div>
</template>
