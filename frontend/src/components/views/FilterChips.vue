<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { X } from '@lucide/vue'
import type { DocField, ListFilter } from '@/types'
import { isFilterableType } from '@/core/fieldRegistry'
import { toCondition, toRow, type DraftRow } from '@/core/filterDraft'
import { filterText, normalizeFilters } from '@/core/filterGroups'
import { isGroup } from '@/core/filterOps'
import FilterConditionRow from '@/components/views/FilterConditionRow.vue'
import { Button } from '@/components/ui/button'
import { ButtonGroup } from '@/components/ui/button-group'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'

/**
 * The active filters as chips: a click edits the condition in place (a group -
 * in the filter editor, `edit`), the cross removes it.
 */
const props = defineProps<{ filters: ListFilter[]; fields: DocField[] }>()
const emit = defineEmits<{
  change: [filters: ListFilter[]]
  /** Open the filter editor at the chip. */
  edit: [anchor: HTMLElement]
}>()

const { t } = useI18n()

const chips = computed(() => props.filters.map((f) => ({
  text: filterText(f, t, props.fields),
  // A filter on a field the editor doesn't know (a link from elsewhere) can only be removed.
  editable: !isGroup(f) && props.fields.some((x) => x.fieldname === f.fieldname),
  group: isGroup(f),
})))

const openIndex = ref<number | null>(null)
const row = ref<DraftRow | null>(null)

// The fields of the filter editor, and the one being edited.
const pickable = computed(() => props.fields.filter(
  (f) => (f.in_filter || f.fieldname === row.value?.fieldname) && isFilterableType(f.fieldtype),
))

function setOpen(i: number, open: boolean) {
  const f = props.filters[i]
  openIndex.value = open ? i : null
  row.value = open && !isGroup(f) ? toRow(f) : null
}

function close() {
  openIndex.value = null
  row.value = null
}

function replace(i: number, filter?: ListFilter) {
  emit('change', normalizeFilters(props.filters.flatMap((f, n) => (n !== i ? [f] : filter ? [filter] : []))))
}

function apply(i: number) {
  const condition = row.value && toCondition(row.value, props.fields)
  if (!condition) return
  close()
  replace(i, condition)
}

/** A Link input's results are teleported to <body>: a click there is not outside. */
function keepOpenForLinkDropdown(e: CustomEvent<{ originalEvent?: Event }>) {
  const target = (e.detail?.originalEvent?.target ?? e.target) as HTMLElement | null
  if (target?.closest?.('[data-link-dropdown]')) e.preventDefault()
}
</script>

<template>
  <div class="flex flex-wrap gap-2" role="group" :aria-label="t('Active filters')">
    <ButtonGroup v-for="(chip, i) in chips" :key="i" class="max-w-full">
      <Popover v-if="chip.editable" :open="openIndex === i" @update:open="setOpen(i, $event)">
        <PopoverTrigger as-child>
          <Button variant="outline" size="sm" class="min-w-0 shrink" :title="chip.text">
            <span class="truncate">{{ chip.text }}</span>
          </Button>
        </PopoverTrigger>
        <PopoverContent
          class="w-[min(560px,calc(100vw-2rem))]" align="start"
          @pointer-down-outside="keepOpenForLinkDropdown"
          @focus-outside="keepOpenForLinkDropdown"
        >
          <FilterConditionRow v-if="row" v-model="row" :fields="pickable" @submit="apply(i)">
            <Button class="shrink-0" @click="apply(i)">{{ t('Apply') }}</Button>
          </FilterConditionRow>
        </PopoverContent>
      </Popover>
      <Button
        v-else variant="outline" size="sm" class="min-w-0 shrink" :title="chip.text" :disabled="!chip.group"
        @click="emit('edit', $event.currentTarget as HTMLElement)"
      >
        <span class="truncate">{{ chip.text }}</span>
      </Button>
      <Button variant="outline" size="icon-sm" :aria-label="t('Remove filter: {filter}', { filter: chip.text })" @click="replace(i)">
        <X />
      </Button>
    </ButtonGroup>
  </div>
</template>
