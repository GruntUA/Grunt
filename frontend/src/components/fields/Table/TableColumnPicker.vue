<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { Settings2 } from '@lucide/vue'
import type { DocField } from '@/types'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

/** Which fields of the row are columns of the grid - the user's own choice. */
const props = defineProps<{ fields: DocField[]; shown: string[]; customized: boolean }>()
const emit = defineEmits<{ change: [fieldnames: string[] | null] }>()

const { t } = useI18n()

function toggle(fieldname: string) {
  const next = props.shown.includes(fieldname)
    ? props.shown.filter((f) => f !== fieldname)
    : [...props.shown, fieldname]
  emit('change', next)
}
</script>

<template>
  <DropdownMenu>
    <DropdownMenuTrigger as-child>
      <Button variant="ghost" size="icon" :title="t('Columns')" :aria-label="t('Columns')"><Settings2 /></Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end" class="max-h-80 overflow-y-auto">
      <DropdownMenuLabel>{{ t('Columns') }}</DropdownMenuLabel>
      <DropdownMenuCheckboxItem
        v-for="f in fields"
        :key="f.fieldname"
        :model-value="shown.includes(f.fieldname)"
        :disabled="shown.length === 1 && shown.includes(f.fieldname)"
        @select.prevent="toggle(f.fieldname)"
      >
        {{ f.label }}
      </DropdownMenuCheckboxItem>
      <template v-if="customized">
        <DropdownMenuSeparator />
        <DropdownMenuItem @select="emit('change', null)">{{ t('Reset to default') }}</DropdownMenuItem>
      </template>
    </DropdownMenuContent>
  </DropdownMenu>
</template>
