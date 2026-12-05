<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { DocType, ShortcutItem } from '@/types'
import { useDocTypeStore } from '@/stores/doctype'
import { getRegisteredViews, isViewAvailable } from '@/core/viewRegistry'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Field, FieldLabel } from '@/components/ui/field'
import DocFiltersEditor from './DocFiltersEditor.vue'

/** The list view and filters a DocType tile opens with. */
const props = defineProps<{
  tile: ShortcutItem
  /** Remounts the filter bar for another tile. */
  editorKey: string
}>()

const emit = defineEmits<{
  'update:view': [value: string | undefined]
  'update:filters': [value: Record<string, unknown> | undefined]
}>()

const { t } = useI18n()
const dtStore = useDocTypeStore()

/** The DocType's own default view - nothing stored. */
const DEFAULT_VIEW = '__default'

const dt = ref<DocType | null>(null)
watch(() => props.tile.link_to, async (name) => {
  dt.value = name ? await dtStore.get(name).catch(() => null) : null
}, { immediate: true })

const views = computed(() =>
  dt.value ? getRegisteredViews().filter(def => isViewAvailable(def, dt.value)) : [],
)

function onView(value: unknown) {
  emit('update:view', !value || value === DEFAULT_VIEW ? undefined : String(value))
}
</script>

<template>
  <template v-if="dt">
    <Field>
      <FieldLabel>{{ t('Open as') }}</FieldLabel>
      <Select :model-value="tile.view || DEFAULT_VIEW" @update:model-value="onView">
        <SelectTrigger class="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem :value="DEFAULT_VIEW">{{ t('Default') }}</SelectItem>
          <SelectItem v-for="def in views" :key="def.type" :value="def.type">
            {{ t(def.label) }}
          </SelectItem>
        </SelectContent>
      </Select>
    </Field>
    <Field>
      <FieldLabel>{{ t('Filters') }}</FieldLabel>
      <DocFiltersEditor
        :dt="dt"
        :model-value="tile.filters"
        :editor-key="editorKey"
        @update:model-value="emit('update:filters', $event ?? undefined)"
      />
    </Field>
  </template>
</template>
