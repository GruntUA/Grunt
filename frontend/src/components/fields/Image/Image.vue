<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Button } from '@/components/ui/button'
import type { BaseFieldProps } from '@/types'
import { ImageIcon, X } from '@lucide/vue'
import { cn } from '@/lib/utils'
import AttachPicker from '@/components/fields/Attach/AttachPicker.vue'
import { useAttachmentField } from '@/components/fields/Attach/useAttachmentField'
import QuickUploadMenu from '@/components/files/QuickUploadMenu.vue'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { t } = useI18n()
const { docContext, isDisabled, currentUrl, filename, quick, onSelect, onUploaded, remove } = useAttachmentField(props, emit)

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
  const files = Array.from(e.dataTransfer?.files ?? []).filter((f) => f.type.startsWith('image/'))
  if (files.length && quick.value && !isDisabled.value) void quickMenu.value?.uploadFiles(files)
}
</script>

<template>
  <div>
    <div
      :class="cn(
        'relative flex h-9 w-full items-center gap-2 rounded-md border border-input bg-transparent px-3 text-sm shadow-sm transition-colors',
        'focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
        isDisabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer hover:border-ring/40',
        error ? 'border-destructive' : '',
        dragging ? 'border-ring bg-accent/40' : '',
      )"
      :aria-busy="quickMenu?.busy || undefined"
      :role="isDisabled || currentUrl ? undefined : 'button'"
      :tabindex="isDisabled ? undefined : 0"
      :aria-label="currentUrl ? t('Replace image') : (field.placeholder || t('Attach an image…'))"
      :aria-invalid="error ? true : undefined"
      @click="openPicker"
      @keydown.enter.prevent="openPicker"
      @keydown.space.prevent="openPicker"
      @dragover.prevent="dragging = quick && !isDisabled"
      @dragleave="dragging = false"
      @drop.prevent="onDrop"
    >
      <img
        v-if="currentUrl"
        :src="currentUrl"
        class="size-6 shrink-0 rounded object-cover"
        :alt="filename ?? ''"
      />
      <ImageIcon v-else class="size-4 shrink-0 text-muted-foreground" />

      <span class="flex-1 truncate" :class="currentUrl ? 'text-foreground' : 'text-muted-foreground'">
        {{ filename ?? (field.placeholder || t('Attach an image…')) }}
      </span>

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
        image-only
        library
        @uploaded="onUploaded"
        @picked="onSelect($event[0])"
      />
    </div>

    <AttachPicker
      v-if="!quick"
      v-model:open="pickerOpen"
      :image-only="true"
      :current-url="currentUrl"
      @select="onSelect"
    />
  </div>
</template>
