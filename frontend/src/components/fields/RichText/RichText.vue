<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { EditorContent } from '@tiptap/vue-3'
import type { DocField } from '@/types'
import type { AttachmentResult } from '@/components/fields/Attach/attachment'
import AttachPicker from '@/components/fields/Attach/AttachPicker.vue'
import type { FileItem } from '@/core/api/files'
import QuickUploadMenu from '@/components/files/QuickUploadMenu.vue'
import { provideRichEditor, useRichEditor } from './editor/useRichEditor'
import { useFullscreen } from './editor/useFullscreen'
import EditorToolbar from './ui/EditorToolbar.vue'
import EditorContextMenu from './ui/EditorContextMenu.vue'
import LinkBubble from './ui/LinkBubble.vue'
import ImageBubble from './ui/ImageBubble.vue'
import BlockHandle from './ui/BlockHandle.vue'
import SlashMenu from './ui/SlashMenu.vue'
import './content.css'

const props = defineProps<{
  field: DocField
  modelValue: unknown
  disabled?: boolean
  error?: string
  maxLength?: number
  placeholder?: string
}>()

const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()

const rich = useRichEditor(props, (_, v) => emit('update:modelValue', v))
provideRichEditor(rich)
const { editor, editable, maxLength: charLimit, picker, onPicked, quick, docContext } = rich

// Quick upload: a file block asks for a source instead of opening the explorer.
// Each upload answers the request that started it: a block asked for while an
// upload runs is turned down, so a gallery never gets a file list's files.
const sources = ref<InstanceType<typeof QuickUploadMenu> | null>(null)
type PickerRequest = NonNullable<typeof picker.value>
let asking: PickerRequest | null = null
watch(picker, (p) => {
  if (!p || !quick()) return
  if (sources.value?.busy) {
    onPicked([])
    return
  }
  asking = p
  sources.value?.open()
})
function answer(results: AttachmentResult[]) {
  const request = asking
  asking = null
  if (!request) return
  if (picker.value === request) onPicked(results)
  else request.resolve(results)
}
const toResults = (items: FileItem[]): AttachmentResult[] =>
  items.map((f) => ({ url: f.url, filename: f.filename, contentType: f.content_type, fileItem: f }))

const documentStyle = props.field.options === 'document'
const fullscreen = useFullscreen(() => editor.value?.commands.focus())

const characters = () => editor.value?.storage.characterCount.characters() ?? 0
const words = () => editor.value?.storage.characterCount.words() ?? 0
</script>

<template>
  <div>
    <!-- Full screen moves the editor to <body> so it can cover the whole page. -->
    <Teleport to="body" :disabled="!fullscreen">
      <div
        data-richtext class="flex flex-col gap-1.5"
        :class="fullscreen && 'fixed inset-0 z-50 overflow-y-auto bg-background px-4 pb-4 sm:px-[max(1rem,calc(50vw-32rem))]'"
      >
        <EditorToolbar v-if="editor && editable()" v-model:fullscreen="fullscreen" :document-style />

        <div
          class="relative border border-border transition-colors focus-within:border-primary focus-within:ring-1 focus-within:ring-primary"
          :class="[
            editable() ? 'rounded-b-md' : 'rounded-md bg-muted/30',
            error && '!border-destructive focus-within:!ring-destructive',
            fullscreen ? 'min-h-[calc(100svh-6rem)] bg-card' : 'min-h-[120px]',
          ]"
        >
          <LinkBubble />
          <ImageBubble />
          <BlockHandle v-if="editable()" />
          <EditorContextMenu>
            <EditorContent
              :editor class="richtext-content py-3 pr-3 text-foreground"
              :class="[documentStyle && 'richtext-document', editable() ? 'pl-8' : 'pl-3']"
            />
          </EditorContextMenu>
        </div>

        <!-- Error is rendered by FieldRenderer -->
        <p v-if="editor" class="self-end text-muted-foreground tabular-nums" aria-live="off">
          <template v-if="charLimit()">{{ characters() }} / {{ charLimit() }}</template>
          <template v-else>{{ t('{words} w · {chars} ch', { words: words(), chars: characters() }) }}</template>
        </p>

        <SlashMenu />
        <QuickUploadMenu
          v-if="quick() && docContext"
          ref="sources"
          as-dialog
          library
          :doctype="docContext.doctype"
          :doc-id="docContext.getId()"
          :image-only="picker?.kind === 'gallery'"
          :multiple="picker?.kind === 'fileList' || picker?.kind === 'gallery'"
          :current-url="picker?.currentUrl"
          :title="picker?.kind === 'link' ? t('Link to a file') : picker?.kind === 'fileEmbed' ? t('File preview') : undefined"
          @uploaded="(items: FileItem[]) => answer(toResults(items))"
          @picked="answer"
          @cancel="answer([])"
        />
        <AttachPicker
          v-else
          :open="!!picker"
          :image-only="picker?.kind === 'gallery'"
          :multiple="picker?.kind === 'fileList' || picker?.kind === 'gallery'"
          :current-url="picker?.currentUrl"
          :title="picker?.kind === 'link' ? t('Link to a file') : picker?.kind === 'fileEmbed' ? t('File preview') : undefined"
          :action-label="picker?.kind === 'link' ? t('Insert link') : picker?.kind === 'fileEmbed' ? t('Insert') : undefined"
          @update:open="(open: boolean) => { if (!open) onPicked([]) }"
          @select="(r: AttachmentResult) => onPicked([r])"
          @select-many="onPicked"
        />
      </div>
    </Teleport>
  </div>
</template>
