<script setup lang="ts">
/**
 * «Constraints and indexes» of a DocType: its composite unique constraints
 * (`unique_together`) and composite indexes (`indexes`), each a row of field
 * chips. A single field's own «Unique» / «Index» stays a field property - the
 * panel lists those fields and opens them in the builder.
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowRight, Plus, TriangleAlert, X } from '@lucide/vue'
import type { DocType } from '@/types'
import { allowedColumns, constraintFields, sameEntry, type ConstraintKind } from '@/core/constraints'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Item, ItemActions, ItemContent, ItemGroup } from '@/components/ui/item'
import { Separator } from '@/components/ui/separator'

const props = defineProps<{ doctype: DocType }>()
const emit = defineEmits<{
  update: [patch: Partial<DocType>]
  'select-field': [fieldname: string]
}>()

const { t } = useI18n()

const available = computed(() => constraintFields(props.doctype))
const byName = computed(() => new Map(available.value.map((f) => [f.fieldname, f])))

function label(fieldname: string): string {
  const f = byName.value.get(fieldname)
  if (!f) return fieldname
  return f.parent ? t('Parent document ({column})', { column: fieldname }) : f.label
}

/** A field no longer stored (deleted, retyped to a layout / Table field): the
 *  save would refuse the entry. */
const allowed = computed(() => ({
  unique_together: allowedColumns('unique_together', props.doctype),
  indexes: allowedColumns('indexes', props.doctype),
}))
const isUnknown = (kind: ConstraintKind, fieldname: string) => !allowed.value[kind].has(fieldname)

const kinds = computed(() => [
  {
    kind: 'unique_together' as ConstraintKind,
    title: t('Unique together'),
    description: t('No two records may have the same values in all of these fields. A record with any of them empty is not checked (on MySQL an empty text counts as a value).'),
    entries: props.doctype.unique_together ?? [],
  },
  {
    kind: 'indexes' as ConstraintKind,
    title: t('Composite indexes'),
    description: t('Speed up lists and reports filtered or sorted by these fields together. The order matters: put the field filtered most often first.'),
    entries: props.doctype.indexes ?? [],
  },
])

function remove(kind: ConstraintKind, index: number) {
  const entries = [...(props.doctype[kind] ?? [])]
  entries.splice(index, 1)
  emit('update', { [kind]: entries })
}

// Adding an entry: fields picked in order

const adding = ref<ConstraintKind | null>(null)
const picked = ref<string[]>([])

function startAdding(kind: ConstraintKind) {
  adding.value = kind
  picked.value = []
}

function toggle(fieldname: string) {
  const at = picked.value.indexOf(fieldname)
  picked.value = at === -1 ? [...picked.value, fieldname] : picked.value.filter((f) => f !== fieldname)
}

const duplicate = computed(() => {
  const kind = adding.value
  if (!kind || picked.value.length < 2) return false
  return (props.doctype[kind] ?? []).some((e) => sameEntry(kind, e, picked.value))
})

function confirmAdding() {
  const kind = adding.value
  if (!kind || picked.value.length < 2 || duplicate.value) return
  emit('update', { [kind]: [...(props.doctype[kind] ?? []), picked.value] })
  adding.value = null
}

// Single-field constraints stay field properties

const singleUnique = computed(() => props.doctype.fields.filter((f) => f.unique))
const singleIndex = computed(() => props.doctype.fields.filter((f) => f.index && !f.unique))
</script>

<template>
  <div class="flex flex-col gap-6">
    <section v-for="k in kinds" :key="k.kind" class="flex flex-col gap-2">
      <div class="flex items-center justify-between gap-2">
        <h3 class="font-medium">{{ k.title }}</h3>
        <Button
          v-if="adding !== k.kind"
          type="button"
          variant="outline"
          size="sm"
          :disabled="available.length < 2"
          @click="startAdding(k.kind)"
        >
          <Plus /> {{ t('Add') }}
        </Button>
      </div>
      <p class="text-sm text-muted-foreground">{{ k.description }}</p>

      <ItemGroup v-if="k.entries.length" class="gap-2">
        <Item v-for="(entry, i) in k.entries" :key="entry.join(' ')" variant="outline" size="sm">
          <ItemContent class="flex-row flex-wrap items-center gap-1.5">
            <template v-for="(f, j) in entry" :key="f">
              <ArrowRight v-if="k.kind === 'indexes' && j" class="size-3 text-muted-foreground" />
              <Badge :variant="isUnknown(k.kind, f) ? 'destructive' : 'secondary'" :title="isUnknown(k.kind, f) ? t('No stored field “{field}” - remove the entry or the save will be refused', { field: f }) : f">
                <TriangleAlert v-if="isUnknown(k.kind, f)" />
                {{ label(f) }}
              </Badge>
            </template>
          </ItemContent>
          <ItemActions>
            <Button type="button" variant="ghost" size="icon-sm" :aria-label="t('Remove')" @click="remove(k.kind, i)">
              <X />
            </Button>
          </ItemActions>
        </Item>
      </ItemGroup>
      <p v-else-if="adding !== k.kind" class="text-sm text-muted-foreground italic">{{ t('None') }}</p>

      <!-- New entry: click the fields in order -->
      <div v-if="adding === k.kind" class="flex flex-col gap-2 rounded-md border border-dashed p-3">
        <p class="text-sm text-muted-foreground">
          {{ k.kind === 'indexes' ? t('Pick two or more fields, in the order of the index.') : t('Pick two or more fields.') }}
        </p>
        <div class="flex flex-wrap gap-1.5">
          <Button
            v-for="f in available"
            :key="f.fieldname"
            type="button"
            size="xs"
            :variant="picked.includes(f.fieldname) ? 'default' : 'outline'"
            :aria-pressed="picked.includes(f.fieldname)"
            @click="toggle(f.fieldname)"
          >
            <span v-if="k.kind === 'indexes' && picked.includes(f.fieldname)" class="tabular-nums">{{ picked.indexOf(f.fieldname) + 1 }}.</span>
            {{ label(f.fieldname) }}
          </Button>
        </div>
        <p v-if="duplicate" class="text-sm text-destructive">{{ t('This entry already exists.') }}</p>
        <div class="flex justify-end gap-2">
          <Button type="button" variant="ghost" size="sm" @click="adding = null">{{ t('Cancel') }}</Button>
          <Button type="button" size="sm" :disabled="picked.length < 2 || duplicate" @click="confirmAdding">
            {{ t('Add') }}
          </Button>
        </div>
      </div>
    </section>

    <Separator />

    <section class="flex flex-col gap-2">
      <h3 class="font-medium">{{ t('Single fields') }}</h3>
      <p class="text-sm text-muted-foreground">
        {{ t('A unique value or an index on one field is set in the field’s own properties - «Unique» and «Index».') }}
      </p>
      <div v-if="singleUnique.length || singleIndex.length" class="flex flex-wrap items-center gap-1.5">
        <Button
          v-for="f in singleUnique"
          :key="f.fieldname"
          type="button"
          variant="outline"
          size="xs"
          @click="emit('select-field', f.fieldname)"
        >
          {{ f.label || f.fieldname }} <Badge variant="secondary">{{ t('Unique') }}</Badge>
        </Button>
        <Button
          v-for="f in singleIndex"
          :key="f.fieldname"
          type="button"
          variant="outline"
          size="xs"
          @click="emit('select-field', f.fieldname)"
        >
          {{ f.label || f.fieldname }} <Badge variant="secondary">{{ t('Index') }}</Badge>
        </Button>
      </div>
    </section>
  </div>
</template>
