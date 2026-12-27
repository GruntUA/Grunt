<script setup lang="ts">
/**
 * A DocType save refused with 409 DUPLICATE_DATA: a unique constraint (a
 * field's «Unique» or a «Unique together» entry) can't be added while records
 * repeat the values. Lists each repeated value and the records holding it -
 * links to open and fix them, then save again.
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ExternalLink } from '@lucide/vue'
import { formatDuplicateValue, type DuplicateData } from '@/core/constraints'
import { docUrl } from '@/core/workspaceUrl'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Item, ItemContent, ItemDescription, ItemGroup, ItemTitle } from '@/components/ui/item'

const props = defineProps<{
  /** The DocType whose records repeat the values. */
  doctype: string
  data: DuplicateData
  /** Column -> its field's label. */
  labels?: Record<string, string>
  /** A child table's rows have no form of their own - names only, no links. */
  linkable?: boolean
}>()
const emit = defineEmits<{ close: [result?: unknown] }>()

const { t } = useI18n()

const columns = computed(() => props.data.columns.map((c) => props.labels?.[c] || c))
</script>

<template>
  <div class="flex flex-col gap-4">
    <p class="text-sm text-muted-foreground">
      {{ t('Records already repeat the values of {fields} - the unique constraint cannot be added. Fix the records and save again.', { fields: columns.join(', ') }) }}
    </p>
    <ItemGroup class="max-h-[50vh] gap-2 overflow-y-auto">
      <Item v-for="(group, i) in data.duplicates" :key="i" variant="outline" size="sm">
        <ItemContent>
          <ItemTitle>{{ formatDuplicateValue(group.value) }}</ItemTitle>
          <ItemDescription class="flex flex-wrap gap-1.5">
            <template v-for="id in group.ids" :key="id">
              <Button v-if="linkable" as-child variant="link" size="xs" class="h-auto p-0">
                <a :href="docUrl(doctype, id)" target="_blank" rel="noopener">
                  {{ id }} <ExternalLink />
                </a>
              </Button>
              <Badge v-else variant="secondary">{{ id }}</Badge>
            </template>
          </ItemDescription>
        </ItemContent>
      </Item>
    </ItemGroup>
    <div class="flex justify-end">
      <Button type="button" @click="emit('close')">{{ t('OK') }}</Button>
    </div>
  </div>
</template>
