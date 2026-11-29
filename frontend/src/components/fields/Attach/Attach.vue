<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Button } from '@/components/ui/button'
import type { BaseFieldProps } from '@/types'
import { Paperclip, X, ExternalLink, Link2 } from '@lucide/vue'
import { cn } from '@/lib/utils'
import AttachPicker from './AttachPicker.vue'
import { useAttachmentField } from './useAttachmentField'
import QuickUploadMenu from '@/components/files/QuickUploadMenu.vue'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()
const {
  docContext, isDisabled, currentUrl, isExternal, filename, quick, onSelect, onUploaded, remove,
} = useAttachmentField(props, emit)

const pickerOpen = ref(false)
const quickMenu = ref<InstanceType<typeof QuickUploadMenu> | null>(null)
const dragging = ref(false)

/** The attach picker - or, with quick upload, the menu of sources. */
function openPicker() {
  if (isDisabled.value) return
  if (quick.value) quickMenu.value?.open()
  else pickerOpen.value = true
}

function onDrop(e: DragEvent) {
  dragging.value = false
  const files = Array.from(e.dataTransfer?.files ?? [])
  if (files.length && quick.value && !isDisabled.value) void quickMenu.value?.uploadFiles(files)
}
</script>

<template>
  <div>
    <div
      :class="cn(
        'relative flex h-9 w-full items-center gap-2 rounded-md border border-input bg-transparent px-3 text-sm shadow-sm transition-colors',
        'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
        isDisabled ? 'cursor-not-allowed opacity-50' : '',
        !currentUrl && !isDisabled ? 'cursor-pointer hover:border-ring/40' : '',
        error ? 'border-destructive' : '',
        dragging ? 'border-ring bg-accent/40' : '',
      )"
      :aria-busy="quickMenu?.busy || undefined"
      :role="!currentUrl && !isDisabled ? 'button' : undefined"
      :tabindex="!currentUrl && !isDisabled ? 0 : undefined"
      :aria-label="!currentUrl ? (field.placeholder || t('Attach a file…')) : undefined"
      :aria-invalid="error ? true : undefined"
      @click="!isDisabled && !currentUrl && openPicker()"
      @keydown.enter.prevent="!currentUrl && openPicker()"
      @keydown.space.prevent="!currentUrl && openPicker()"
      @dragover.prevent="dragging = quick && !isDisabled"
      @dragleave="dragging = false"
      @drop.prevent="onDrop"
    >
      <Link2 v-if="isExternal" class="size-4 shrink-0 text-muted-foreground" />
      <Paperclip v-else class="size-4 shrink-0 text-muted-foreground" />

      <!-- File attached: filename opens the file in a new tab; a link shows its address on hover -->
      <a
        v-if="currentUrl"
        :href="currentUrl"
        :title="isExternal ? currentUrl : undefined"
        target="_blank"
        rel="noopener noreferrer"
        class="flex min-w-0 flex-1 items-center gap-1 truncate text-primary hover:underline"
        @click.stop
      >
        <span class="truncate">{{ filename ?? currentUrl }}</span>
        <ExternalLink class="size-3 shrink-0" />
      </a>

      <span v-else class="flex-1 truncate text-muted-foreground">
        {{ field.placeholder || t('Attach a file…') }}
      </span>

      <Button
        v-if="currentUrl && !isDisabled"
        type="button"
        variant="ghost"
        size="icon-xs"
        class="text-muted-foreground"
        :title="t('Replace file')"
        :aria-label="t('Replace file')"
        @click.stop="openPicker"
      >
        <Paperclip />
      </Button>

      <Button
        v-if="currentUrl && !isDisabled"
        type="button"
        variant="ghost"
        size="icon-xs"
        class="text-muted-foreground hover:text-destructive"
        :title="t('Remove attachment')"
        :aria-label="t('Remove attachment')"
        @click.stop="remove"
      >
        <X />
      </Button>

      <QuickUploadMenu
        v-if="quick && docContext"
        ref="quickMenu"
        :doctype="docContext.doctype"
        :doc-id="docContext.getId()"
        :current-url="currentUrl"
        library
        @uploaded="onUploaded"
        @picked="onSelect($event[0])"
      />
    </div>

    <AttachPicker
      v-if="!quick"
      v-model:open="pickerOpen"
      :image-only="false"
      :current-url="currentUrl"
      @select="onSelect"
    />
  </div>
</template>
