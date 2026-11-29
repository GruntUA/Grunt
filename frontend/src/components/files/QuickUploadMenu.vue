<script setup lang="ts">
/**
 * Quick upload to a document - no folder to choose: «From the computer»,
 * «Photo from the camera», «From a link» and «From my files». The server
 * files the upload into My files / Attachments / <DocType> / <document>
 * (`auto_folder`, grunt.storage.attachments) and attaches it to the document
 * - pending until the first save when the document has no id yet.
 *
 * The host draws its own trigger and calls `open()`; the menu is anchored to
 * the host's box (an absolutely placed anchor - give the parent `relative`).
 * `uploadFiles()` takes files dropped on the host.
 *
 * The hidden file inputs stop their click, so a host that opens the menu
 * on click doesn't reopen it.
 *
 * `asDialog` shows the sources as buttons in a small dialog instead - for a
 * host that asks for files from code (the rich-text editor's file blocks), with
 * no box to anchor a menu to; closing it without a choice emits `cancel`.
 *
 * Apps add their own sources after the core's (core/fileSources.ts - e.g. a
 * scanner): the files a source makes are uploaded like the computer's.
 *
 * Emits `uploaded` with the new files; «From my files» opens the attach
 * picker and emits `picked` with what was chosen there.
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Camera, FolderOpen, Link, Upload } from '@lucide/vue'
import { filesApi, type FileItem } from '@/core/api/files'
import { useToast } from '@/core/composables/useToast'
import AttachPicker from '@/components/fields/Attach/AttachPicker.vue'
import type { AttachmentResult } from '@/components/fields/Attach/attachment'
import CameraCapture from '@/components/files/CameraCapture.vue'
import FileSourceDialog from '@/components/files/FileSourceDialog.vue'
import { fileSources, type FileSource, type FileSourceContext } from '@/core/fileSources'
import { useAuthStore } from '@/stores/auth'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

const props = defineProps<{
  doctype: string
  /** The document's id; empty - not saved yet (the upload waits for the save). */
  docId?: string | null
  /** Images only (an Image field). */
  imageOnly?: boolean
  /** Take several files at once. */
  multiple?: boolean
  /** Offer «From my files» (the attach picker). */
  library?: boolean
  /** The file the host holds now - the picker opens on it. */
  currentUrl?: string | null
  /** The sources as buttons in a dialog, not a menu (see above). */
  asDialog?: boolean
  /** The dialog's title (`asDialog`). */
  title?: string
}>()

const emit = defineEmits<{
  uploaded: [items: FileItem[]]
  picked: [results: AttachmentResult[]]
  cancel: []
}>()

const { t } = useI18n()
const toast = useToast()

const menuOpen = ref(false)
const busy = ref(false)
const filesInput = ref<HTMLInputElement | null>(null)
const cameraInput = ref<HTMLInputElement | null>(null)
const cameraOpen = ref(false)
const pickerOpen = ref(false)

function target() {
  return { attachedToDoctype: props.doctype, attachedToId: props.docId || undefined, autoFolder: true }
}

function errorText(err: unknown): string | null {
  const res = (err as { response?: { status?: number; data?: { detail?: unknown; error?: { message?: string } } } }).response
  if (res?.status === 403) return null // the client already said so
  const detail = res?.data?.detail
  if (typeof detail === 'string') return detail
  if (res?.data?.error?.message) return res.data.error.message
  return err instanceof Error ? err.message : t('Something went wrong')
}

const isImage = (type: string | null | undefined) => !!type && type.startsWith('image/')

async function uploadFiles(list: File[]) {
  // `accept="image/*"` is only a hint to the browser's dialog: drop the rest.
  const wanted = props.imageOnly ? list.filter((f) => isImage(f.type)) : list
  if (wanted.length < list.length) toast.error(t('Only images can be added here'))
  const files = props.multiple ? wanted : wanted.slice(0, 1)
  if (!files.length || busy.value) return
  busy.value = true
  const done: FileItem[] = []
  try {
    for (const file of files) {
      try {
        done.push(await filesApi.upload(file, target()))
      } catch (err) {
        const text = errorText(err)
        if (text) toast.error(text, t('Not uploaded: {name}', { name: file.name }))
      }
    }
  } finally {
    busy.value = false
  }
  if (done.length) emit('uploaded', done)
}

function onPicked(e: Event) {
  const input = e.target as HTMLInputElement
  const picked = Array.from(input.files ?? [])
  input.value = ''
  void uploadFiles(picked)
}

/** The webcam; without camera access in the browser - the device's own picker. */
function openCamera() {
  if ('mediaDevices' in navigator && 'getUserMedia' in navigator.mediaDevices) cameraOpen.value = true
  else cameraInput.value?.click()
}

function onCaptured(file: File) {
  cameraOpen.value = false
  void uploadFiles([file])
}

// Asked in its own dialog, not useDialog().prompt: the host may be the Grunt dialog.
const linkOpen = ref(false)
const linkUrl = ref('')

function fromLink() {
  linkUrl.value = ''
  linkOpen.value = true
}

async function commitLink() {
  const url = linkUrl.value.trim()
  if (!url || busy.value) return
  linkOpen.value = false
  busy.value = true
  try {
    const item = await filesApi.uploadFromUrl(url, undefined, target())
    // The type is known only once it's downloaded; an image field takes images only.
    if (props.imageOnly && !isImage(item.content_type)) {
      toast.error(t('The link does not point to an image'))
      return
    }
    emit('uploaded', [item])
  } catch (err) {
    const text = errorText(err)
    if (text) toast.error(text, t('Could not download the file'))
  } finally {
    busy.value = false
  }
}

// Apps' sources: their dialog makes files, uploaded here like any others.
const sourceContext = computed<FileSourceContext>(() => ({
  imageOnly: !!props.imageOnly, multiple: !!props.multiple, doctype: props.doctype, docId: props.docId,
}))
const auth = useAuthStore()
const appSources = ref<FileSource[]>([])
const activeSource = ref<FileSource | null>(null)

function onSourceFiles(files: File[]) {
  void uploadFiles(files)
}

function onLibrary(results: AttachmentResult[]) {
  if (results.length) emit('picked', results)
}

// asDialog: the sources dialog; a choice closes it without `cancel`.
const sourcesOpen = ref(false)
let chosen = false

function choose(run: () => void) {
  chosen = true
  sourcesOpen.value = false
  run()
}

function onSourcesOpen(open: boolean) {
  sourcesOpen.value = open
  if (!open && !chosen) emit('cancel')
}

function open() {
  if (busy.value) return
  appSources.value = fileSources(sourceContext.value, auth.user?.apps)
  if (props.asDialog) {
    chosen = false
    sourcesOpen.value = true
  } else {
    menuOpen.value = true
  }
}

defineExpose({ open, uploadFiles, busy })
</script>

<template>
  <Dialog v-if="asDialog" :open="sourcesOpen" @update:open="onSourcesOpen">
    <DialogContent class="sm:max-w-sm">
      <DialogHeader>
        <DialogTitle>{{ title ?? t('Add files') }}</DialogTitle>
      </DialogHeader>
      <div class="flex flex-col gap-2">
        <Button variant="outline" class="justify-start" @click="choose(() => filesInput?.click())">
          <Upload />{{ t('From the computer') }}
        </Button>
        <Button variant="outline" class="justify-start" @click="choose(openCamera)">
          <Camera />{{ t('Photo from the camera') }}
        </Button>
        <Button variant="outline" class="justify-start" @click="choose(fromLink)">
          <Link />{{ t('From a link') }}
        </Button>
        <Button v-for="s in appSources" :key="s.id" variant="outline" class="justify-start"
          @click="choose(() => { activeSource = s })">
          <component :is="s.icon" v-if="s.icon" />{{ t(s.label) }}
        </Button>
        <Button v-if="library" variant="outline" class="justify-start" @click="choose(() => { pickerOpen = true })">
          <FolderOpen />{{ t('From my files…') }}
        </Button>
      </div>
    </DialogContent>
  </Dialog>
  <DropdownMenu v-else v-model:open="menuOpen">
    <DropdownMenuTrigger as-child>
      <span class="pointer-events-none absolute inset-0" aria-hidden="true" tabindex="-1" />
    </DropdownMenuTrigger>
    <DropdownMenuContent align="start" class="w-56" @close-auto-focus.prevent>
      <DropdownMenuItem @select="filesInput?.click()">
        <Upload />{{ t('From the computer') }}
      </DropdownMenuItem>
      <DropdownMenuItem @select="openCamera">
        <Camera />{{ t('Photo from the camera') }}
      </DropdownMenuItem>
      <DropdownMenuItem @select="fromLink">
        <Link />{{ t('From a link') }}
      </DropdownMenuItem>
      <DropdownMenuItem v-for="s in appSources" :key="s.id" @select="activeSource = s">
        <component :is="s.icon" v-if="s.icon" />{{ t(s.label) }}
      </DropdownMenuItem>
      <template v-if="library">
        <DropdownMenuSeparator />
        <DropdownMenuItem @select="pickerOpen = true">
          <FolderOpen />{{ t('From my files…') }}
        </DropdownMenuItem>
      </template>
    </DropdownMenuContent>
  </DropdownMenu>

  <input ref="filesInput" type="file" class="hidden" :multiple="multiple"
    :accept="imageOnly ? 'image/*' : undefined" @click.stop @change="onPicked" />
  <input ref="cameraInput" type="file" accept="image/*" capture="environment" class="hidden" @click.stop @change="onPicked" />

  <Dialog :open="cameraOpen" @update:open="cameraOpen = $event">
    <DialogContent class="flex h-[min(640px,88vh)] flex-col gap-0 overflow-hidden p-0 sm:max-w-3xl">
      <DialogHeader class="shrink-0 px-4 pt-4 pb-3">
        <DialogTitle class="font-semibold">{{ t('Photo from the camera') }}</DialogTitle>
      </DialogHeader>
      <CameraCapture v-if="cameraOpen" @capture="onCaptured" @close="cameraOpen = false" />
    </DialogContent>
  </Dialog>

  <Dialog v-model:open="linkOpen">
    <DialogContent class="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>{{ t('From a link') }}</DialogTitle>
      </DialogHeader>
      <form class="contents" @submit.prevent="commitLink">
        <Input v-model="linkUrl" type="url" placeholder="https://" :aria-label="t('Link to the file')" autofocus />
        <DialogFooter>
          <Button type="button" variant="outline" @click="linkOpen = false">{{ t('Cancel') }}</Button>
          <Button type="submit" :disabled="!linkUrl.trim()">{{ t('Download') }}</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>

  <FileSourceDialog :source="activeSource" :context="sourceContext"
    @files="onSourceFiles" @close="activeSource = null" />

  <AttachPicker v-if="library" v-model:open="pickerOpen" :image-only="imageOnly" :multiple="multiple"
    :current-url="currentUrl" @select="onLibrary([$event])" @select-many="onLibrary" />
</template>
