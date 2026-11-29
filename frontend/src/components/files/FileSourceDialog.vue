<script setup lang="ts">
/**
 * The dialog of an app's file source (core/fileSources.ts): titled with its
 * label, the source's component inside. Emits `files` with what the source
 * made - the host uploads them - and closes; closing without them is a cancel.
 */
import { computed, defineAsyncComponent, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import type { FileSource, FileSourceContext } from '@/core/fileSources'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'

const props = defineProps<{
  /** The source to show; `null` - closed. */
  source: FileSource | null
  context: FileSourceContext
}>()

const emit = defineEmits<{
  files: [files: File[]]
  close: []
}>()

const { t } = useI18n()

// One async wrapper per source: switching sources doesn't reload a loaded one.
const loaded = new Map<string, Component>()
const body = computed<Component | null>(() => {
  const source = props.source
  if (!source) return null
  let c = loaded.get(source.id)
  if (!c) {
    c = defineAsyncComponent(() => source.component().then((m) => ('default' in m ? m.default : m) as Component))
    loaded.set(source.id, c)
  }
  return c
})

function onFiles(files: File[]) {
  emit('close')
  if (files.length) emit('files', files)
}
</script>

<template>
  <Dialog :open="!!source" @update:open="(open) => { if (!open) emit('close') }">
    <DialogContent :class="source?.wide ? 'flex h-[min(680px,88vh)] flex-col gap-0 overflow-hidden p-0 sm:max-w-4xl' : 'sm:max-w-md'">
      <DialogHeader :class="source?.wide ? 'shrink-0 px-4 pt-4 pb-3' : undefined">
        <DialogTitle :class="source?.wide ? 'font-semibold' : undefined">{{ source ? t(source.label) : '' }}</DialogTitle>
      </DialogHeader>
      <component :is="body" v-if="body" v-bind="context" @files="onFiles" @cancel="emit('close')" />
    </DialogContent>
  </Dialog>
</template>
