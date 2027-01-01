<script setup lang="ts">
import { watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import DeleteImpactPanel from '@/components/views/DeleteImpactPanel.vue'
import { useDeleteImpact } from '@/core/composables/useDeleteImpact'
import type { DeleteOptions } from '@/core/api/docs'

const props = defineProps<{
  showDelete: boolean
  showLeave: boolean
  doctype?: string
  docId?: string | null
}>()

const { t } = useI18n()

const emit = defineEmits<{
  (e: 'update:showDelete', val: boolean): void
  (e: 'update:showLeave', val: boolean): void
  (e: 'confirmDelete', options: DeleteOptions): void
  (e: 'confirmLeave'): void
  (e: 'cancelLeave'): void
}>()

const removal = useDeleteImpact(() => props.doctype, () => (props.docId ? [props.docId] : []))
const { canDelete, canReassign } = removal

watch(() => props.showDelete, (open) => (open ? removal.open() : removal.reset()))

function confirm() {
  emit('confirmDelete', removal.options.value)
}
</script>

<template>
  <div>
    <!-- Delete confirmation -->
    <Dialog :open="showDelete" @update:open="emit('update:showDelete', $event)">
      <DialogContent class="w-[440px]" :show-close-button="false">
        <DialogHeader>
          <DialogTitle class="text-base">{{ t('Delete document?') }}</DialogTitle>
        </DialogHeader>

        <DeleteImpactPanel :state="removal">
          <p class="text-muted-foreground">
            {{ t('This cannot be undone. All related data will be deleted permanently.') }}
          </p>
        </DeleteImpactPanel>

        <DialogFooter>
          <Button variant="ghost" @click="emit('update:showDelete', false)">{{ t('Cancel') }}</Button>
          <Button variant="destructive" :disabled="!canDelete" @click="confirm">
            {{ canReassign ? t('Delete and reassign') : t('Delete') }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <!-- Unsaved leave confirmation -->
    <Dialog :open="showLeave" @update:open="emit('update:showLeave', $event)">
      <DialogContent class="w-[400px]" :show-close-button="false">
        <DialogHeader>
          <DialogTitle class="text-base">{{ t('Unsaved changes') }}</DialogTitle>
        </DialogHeader>
        <p class="text-muted-foreground">{{ t('You have changes that will be lost if you leave this page. Leave without saving?') }}</p>
        <DialogFooter>
          <Button variant="ghost" @click="emit('cancelLeave')">{{ t('Stay') }}</Button>
          <Button variant="destructive" @click="emit('confirmLeave')">{{ t('Leave') }}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
