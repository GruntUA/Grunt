<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowDown, ArrowUp, ChevronDown, ListFilter } from '@lucide/vue'
import type { DocField } from '@/types'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Separator } from '@/components/ui/separator'
import type { SortDir } from './useTableView'

/** A column heading that opens its menu: sorting and a filter by the values the column has. */
const props = defineProps<{
  field: DocField
  sort: SortDir | null
  /** The chosen cell texts; empty - no filter. */
  chosen: string[]
  /** The column's texts with their row counts - read when the menu opens. */
  values: () => { text: string; count: number }[]
}>()
const emit = defineEmits<{ sort: [dir: SortDir | null]; filter: [texts: string[]] }>()

const { t } = useI18n()
const open = ref(false)

/** The values, and any chosen one no row has any more - it can still be unticked. */
const options = computed(() => {
  if (!open.value) return []
  const found = props.values()
  const gone = props.chosen.filter((c) => !found.some((v) => v.text === c))
  return [...found, ...gone.map((text) => ({ text, count: 0 }))]
})

function sortBy(dir: SortDir) {
  emit('sort', props.sort === dir ? null : dir)
  open.value = false
}

function toggle(text: string) {
  emit('filter', props.chosen.includes(text) ? props.chosen.filter((c) => c !== text) : [...props.chosen, text])
}
</script>

<template>
  <Popover v-model:open="open">
    <PopoverTrigger as-child>
      <Button variant="ghost" size="sm" class="-ml-2 px-2" :title="field.description || undefined">
        <span>{{ field.label }}<span v-if="field.required" class="text-destructive"> *</span></span>
        <ArrowUp v-if="sort === 'asc'" />
        <ArrowDown v-else-if="sort === 'desc'" />
        <ListFilter v-if="chosen.length" class="text-primary" />
        <ChevronDown v-if="!sort && !chosen.length" class="text-muted-foreground" />
      </Button>
    </PopoverTrigger>
    <PopoverContent align="start" class="w-64 p-1">
      <Button
        v-for="dir in (['asc', 'desc'] as const)"
        :key="dir"
        :variant="sort === dir ? 'secondary' : 'ghost'"
        size="sm"
        class="w-full justify-start"
        :aria-pressed="sort === dir"
        @click="sortBy(dir)"
      >
        <component :is="dir === 'asc' ? ArrowUp : ArrowDown" />
        {{ dir === 'asc' ? t('Ascending') : t('Descending') }}
      </Button>
      <Separator class="my-1" />
      <Command multiple :model-value="chosen">
        <CommandInput :placeholder="t('Search…')" />
        <CommandList class="max-h-60">
          <CommandEmpty>{{ t('Nothing found') }}</CommandEmpty>
          <CommandGroup>
            <CommandItem v-for="v in options" :key="v.text" :value="v.text" @select.prevent="toggle(v.text)">
              <Checkbox :model-value="chosen.includes(v.text)" tabindex="-1" aria-hidden="true" class="pointer-events-none" />
              <span class="min-w-0 flex-1 truncate" :class="!v.text && 'text-muted-foreground'">{{ v.text || t('(empty)') }}</span>
              <span class="text-muted-foreground tabular-nums">{{ v.count }}</span>
            </CommandItem>
          </CommandGroup>
        </CommandList>
      </Command>
      <Button v-if="chosen.length" variant="ghost" size="sm" class="w-full" @click="emit('filter', [])">
        {{ t('Clear') }}
      </Button>
    </PopoverContent>
  </Popover>
</template>
