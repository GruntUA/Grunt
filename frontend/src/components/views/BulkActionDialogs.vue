<script setup lang="ts">
/**
 * The bulk dialogs of a list - edit and delete (with replace-on-delete) of the
 * selection, and fast delete of every matching row. The list actions («Дії ▾»,
 * «⋯») open them through LIST_BULK_UI; the results go back as events.
 */
import { ref, computed, watch, inject } from 'vue'
import { useI18n } from 'vue-i18n'
import { Loader2, AlertTriangle, Zap } from '@lucide/vue'
import type { DocField } from '@/types'
import { getNonPhysicalTypeSet, getAsyncFieldComponent } from '@/core/fieldRegistry'
import { Button } from '@/components/ui/button'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import DeleteImpactPanel from '@/components/views/DeleteImpactPanel.vue'
import { useDeleteImpact } from '@/core/composables/useDeleteImpact'
import type { DeleteOptions } from '@/core/api/docs'
import { LIST_BULK_UI } from '@/core/composables/useListBulkUi'

const props = defineProps<{
  count: number
  /** Rows the list matches - what fast delete removes. */
  total?: number
  editableFields?: DocField[]
  doctype?: string
  selectedIds?: string[]
}>()

const emit = defineEmits<{
  (e: 'delete', options: DeleteOptions, ids: string[]): void
  (e: 'update', field: string, value: unknown): void
  (e: 'fastDelete'): void
}>()

const { t } = useI18n()
const showDeleteModal = ref(false)

const removal = useDeleteImpact(() => props.doctype, () => props.selectedIds ?? [])
const { names, canDelete, canReassign } = removal
watch(showDeleteModal, (open) => (open ? removal.open() : removal.reset()))

function confirmDelete() {
  emit('delete', removal.options.value, names.value)
  showDeleteModal.value = false
}
const showFastDeleteModal = ref(false)
const showUpdateModal = ref(false)
const updateField = ref('')
const updateValue = ref<unknown>(null)
const updateSaving = ref(false)


const NON_PHYSICAL = getNonPhysicalTypeSet()
const updatableFields = computed(() =>
  (props.editableFields ?? []).filter(f => !NON_PHYSICAL.has(f.fieldtype) && !f.read_only)
)

// The field object for the currently picked fieldname - drives which control is
// rendered for the "new value" input (Link picker, Select, Date, Check, …).
const selectedField = computed(() =>
  updatableFields.value.find(f => f.fieldname === updateField.value) ?? null
)
const valueComponent = computed(() =>
  selectedField.value ? getAsyncFieldComponent(selectedField.value.fieldtype) : null
)

// Reset the value whenever the target field changes - a value entered for one
// fieldtype is meaningless for the next.
watch(updateField, () => { updateValue.value = null })

// The dialogs the `bulk` actions ask for - listview.bulk_edit() /
// bulk_delete() / fast_delete() - from the list page.
const bulkUi = inject(LIST_BULK_UI, null)

watch(
  () => bulkUi?.request.value,
  (request) => {
    if (!request || !bulkUi) return
    bulkUi.request.value = null
    if (request === 'edit') openUpdateModal()
    else if (request === 'delete') showDeleteModal.value = true
    else if (request === 'fast-delete') showFastDeleteModal.value = true
  },
)

function openUpdateModal() {
  updateField.value = updatableFields.value[0]?.fieldname ?? ''
  updateValue.value = null
  showUpdateModal.value = true
}

async function submitUpdate() {
  if (!updateField.value) return
  updateSaving.value = true
  try {
    emit('update', updateField.value, updateValue.value)
    showUpdateModal.value = false
  } finally {
    updateSaving.value = false
  }
}
</script>

<template>
  <!-- Delete confirmation -->
  <Dialog v-model:open="showDeleteModal">
    <DialogContent class="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>{{ t('Confirm Deletion') }}</DialogTitle>
        <DialogDescription>
          {{ t('You are about to delete {n} records. This cannot be undone.', { n: String(names.length) }) }}
        </DialogDescription>
      </DialogHeader>

      <DeleteImpactPanel :state="removal" />

      <DialogFooter>
        <Button variant="outline" @click="showDeleteModal = false">{{ t('Cancel') }}</Button>
        <Button variant="destructive" :disabled="!canDelete" @click="confirmDelete">
          {{ canReassign ? t('Delete and reassign') : t('Delete') }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>

  <!-- Fast delete confirmation (System Manager) -->
  <Dialog v-model:open="showFastDeleteModal">
    <DialogContent class="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>{{ t('Fast delete') }}</DialogTitle>
        <DialogDescription>
          {{ t('Delete {n} records directly via SQL — no lifecycle hooks, no per-record ActivityLog.', { n: String(total ?? 0) }) }}
        </DialogDescription>
      </DialogHeader>

      <Alert variant="destructive">
        <AlertTriangle />
        <AlertDescription>
          {{ t('This cannot be undone. before_delete / after_delete hooks do not run. Use only to bulk-clean test or imported data.') }}
        </AlertDescription>
      </Alert>

      <DialogFooter>
        <Button variant="outline" @click="showFastDeleteModal = false">{{ t('Cancel') }}</Button>
        <Button variant="destructive" @click="showFastDeleteModal = false; emit('fastDelete')">
          <Zap />
          {{ t('Delete') }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>

  <!-- Bulk update dialog -->
  <Dialog v-model:open="showUpdateModal">
    <DialogContent class="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>{{ t('Bulk Update') }}</DialogTitle>
        <DialogDescription>
          {{ t('This updates the field on all {n} selected records.', { n: String(count) }) }}
        </DialogDescription>
      </DialogHeader>

      <div class="grid gap-4">
        <div class="grid gap-2">
          <Label>{{ t('Choose a field') }}</Label>
          <Select v-model="updateField">
            <SelectTrigger class="w-full">
              <SelectValue :placeholder="t('Select field…')" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem v-for="opt in updatableFields" :key="opt.fieldname" :value="opt.fieldname">{{ opt.label }}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div v-if="selectedField" class="grid gap-2">
          <Label>{{ t('New value') }}</Label>
          <component
            :is="valueComponent"
            :key="selectedField.fieldname"
            :field="selectedField"
            :model-value="updateValue"
            @update:model-value="updateValue = $event"
          />
        </div>
      </div>

      <DialogFooter>
        <Button variant="outline" @click="showUpdateModal = false">{{ t('Cancel') }}</Button>
        <Button :disabled="!updateField || updateSaving" @click="submitUpdate">
          <Loader2 v-if="updateSaving" class="animate-spin" />
          {{ t('Apply') }}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
