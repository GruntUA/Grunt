<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Filter, X, Bookmark, Plus, Users, Package } from '@lucide/vue'
import type { DocField, FilterGroup, ListFilter } from '@/types'
import { conditionsOf, filterText } from '@/core/filterGroups'
import { fromDraft, isDraftGroup, newRow, toDraft, type DraftGroup, type FilterDraft } from '@/core/filterDraft'
import { isFilterableType } from '@/core/fieldRegistry'
import { isGroup } from '@/core/filterOps'
import FilterConditionRow from '@/components/views/FilterConditionRow.vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ButtonGroup } from '@/components/ui/button-group'
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import type { ListFilterReset } from '@/core/composables/useListFilterReset'
import { savedFiltersApi, type FilterSharing, type SavedFilter } from '@/core/api/savedFilters'
import { useAuthStore } from '@/stores/auth'
import { useToast } from '@/core/composables/useToast'
import { N_ } from '@/plugins/i18n'

const props = defineProps<{
  fields: DocField[]
  doctype?: string
  initialFilters?: ListFilter[]
  /** Offer every data field, not just `in_filter` ones (dashboard widget config). */
  allFields?: boolean
  /** Widens the trigger's ✕ to reset search and quick filters too (list toolbar). */
  reset?: ListFilterReset | null
  /** Offer AND/OR: "any condition" and groups. */
  groups?: boolean
}>()

const emit = defineEmits<{ change: [filters: ListFilter[]] }>()

const { t } = useI18n()

const MATCHES: { value: FilterGroup['match']; label: string }[] = [
  { value: 'all', label: N_('All conditions') },
  { value: 'any', label: N_('Any condition') },
]
const activeFilters = ref<ListFilter[]>(props.initialFilters ?? [])
// Filters can be cleared from outside too (list empty state -> «Скинути фільтри»).
watch(() => props.initialFilters, (v) => { activeFilters.value = v ?? [] })

// Filter popover
const isFilterOpen = ref(false)
const filterAnchorEl = ref<HTMLElement | null>(null)

// Saved filters - on the server, own or shared with roles / everyone
// (grunt/api/v1/saved_filters.py). Only the owner deletes one.
const auth = useAuthStore()
const toast = useToast()
const savedPresets = ref<SavedFilter[]>([])
const showSaveName = ref(false)
const presetNameInput = ref('')
const presetSharing = ref<FilterSharing>('Nobody')
const presetRoles = ref<string[]>([])
// Share with one's own roles - no role directory to pick from.
const myRoles = computed(() => (auth.user?.roles ?? []).filter((r) => r !== 'All' && r !== 'Guest'))

// Without groups (a report) one that has them can't be applied as it was meant.
const shownPresets = computed(() =>
  props.groups ? savedPresets.value : savedPresets.value.filter((p) => !p.filters.some(isGroup)))

async function loadPresets() {
  if (!props.doctype) return
  try {
    savedPresets.value = await savedFiltersApi.list(props.doctype)
    await migrateLocalPresets()
  } catch {
    savedPresets.value = []
  }
}

// Presets from before they lived on the server (localStorage) - sent up once as
// the user's own, then the local copy goes.
async function migrateLocalPresets() {
  const key = `grunt_filter_presets_${props.doctype}`
  let local: { name: string; filters: ListFilter[] }[] = []
  try {
    local = JSON.parse(localStorage.getItem(key) ?? '[]')
  } catch { /* unreadable - drop it */ }
  if (!Array.isArray(local) || !local.length) return
  const have = new Set(savedPresets.value.filter((p) => p.mine).map((p) => p.title))
  for (const p of local) {
    if (p?.name && p.filters?.length && !have.has(p.name)) {
      savedPresets.value.push(await savedFiltersApi.save(props.doctype!, p.name, p.filters))
    }
  }
  try { localStorage.removeItem(key) } catch { /* ignore */ }
}

watch(() => props.doctype, () => { void loadPresets() }, { immediate: true })

async function savePreset() {
  const name = presetNameInput.value.trim()
  const filters = fromDraft(draft.value, props.fields)
  if (!name || !filters.length || !props.doctype) return
  if (presetSharing.value === 'Roles' && !presetRoles.value.length) return
  try {
    const saved = await savedFiltersApi.save(
      props.doctype, name, filters, presetSharing.value, presetSharing.value === 'Roles' ? presetRoles.value : [],
    )
    savedPresets.value = [...savedPresets.value.filter((p) => !(p.mine && p.title === name)), saved]
      .sort((a, b) => a.title.localeCompare(b.title))
  } catch {
    toast.error(t('Could not save the filter'))
    return
  }
  showSaveName.value = false
  presetNameInput.value = ''
  presetSharing.value = 'Nobody'
  presetRoles.value = []
  activeFilters.value = filters
  emitChange()
}

function applyPreset(preset: SavedFilter) {
  draft.value = toDraft(preset.filters)
}

async function deletePreset(preset: SavedFilter) {
  try {
    await savedFiltersApi.remove(preset.name)
    savedPresets.value = savedPresets.value.filter((p) => p.name !== preset.name)
  } catch {
    toast.error(t('Could not delete the filter'))
  }
}

function toggleRole(role: string, on: boolean) {
  presetRoles.value = on ? [...presetRoles.value, role] : presetRoles.value.filter((r) => r !== role)
}

// Field list
// A field already filtered on (e.g. a dashboard drill-down URL) stays pickable
// even without `in_filter`, so its row renders and can be edited.
const filterableFields = computed(() => {
  const used = new Set([
    ...conditionsOf(activeFilters.value),
    ...draft.value.items.flatMap(i => (isDraftGroup(i) ? i.rows : [i])),
  ].map(f => f.fieldname))
  return props.fields.filter(f =>
    (props.allFields || f.in_filter || used.has(f.fieldname))
    && isFilterableType(f.fieldtype),
  )
})

// Edited freely inside the popover, committed on Apply.
const draft = ref<FilterDraft>({ match: 'all', items: [] })

const emptyRow = () => newRow(filterableFields.value[0])

watch(isFilterOpen, (open) => {
  if (!open) return
  draft.value = toDraft(activeFilters.value)
  if (!draft.value.items.length) draft.value.items.push(emptyRow())
})

/** A new group joins its rows the other way than the filter does - the same way would add nothing. */
function addGroup() {
  draft.value.items.push({
    match: draft.value.match === 'any' ? 'all' : 'any',
    rows: [emptyRow(), emptyRow()],
    nested: [],
  })
}

function removeRow(group: DraftGroup, i: number, groupIndex: number) {
  group.rows.splice(i, 1)
  if (!group.rows.length && !group.nested.length) draft.value.items.splice(groupIndex, 1)
}

function applyDraft() {
  activeFilters.value = fromDraft(draft.value, props.fields)
  isFilterOpen.value = false
  emitChange()
}

function clearAll() {
  activeFilters.value = []
  isFilterOpen.value = false
  emitChange()
}

const canClear = computed(() => activeFilters.value.length > 0 || !!props.reset?.active.value)

function clearEverything() {
  if (!props.reset) return clearAll()
  isFilterOpen.value = false
  props.reset.clear()
}

function emitChange() {
  emit('change', activeFilters.value)
}

const count = computed(() => conditionsOf(activeFilters.value).length)

/** Open the editor at *anchor* (a chip of the list). */
function open(anchor: HTMLElement) {
  filterAnchorEl.value = anchor
  isFilterOpen.value = true
}
defineExpose({ open })

function toggleFilter(event: Event) {
  if (isFilterOpen.value) { isFilterOpen.value = false; return }
  filterAnchorEl.value = event.currentTarget as HTMLElement
  isFilterOpen.value = true
}

/**
 * Link/MultiLink filter inputs teleport their result dropdown to <body>, outside
 * this popover's DOM subtree - without this, clicking a result reads as an
 * "outside" interaction and closes the whole filter popover before the click
 * can register.
 */
function keepOpenForLinkDropdown(e: CustomEvent<{ originalEvent?: Event }>) {
  const target = (e.detail?.originalEvent?.target ?? e.target) as HTMLElement | null
  if (target?.closest?.('[data-link-dropdown]')) e.preventDefault()
}
</script>

<template>
  <div class="flex flex-wrap items-center gap-2">
    <!-- Trigger -->
    <ButtonGroup>
      <Button variant="outline" @click="toggleFilter">
        <Filter />
        {{ t('Filter') }}
        <Badge v-if="count" variant="secondary" class="rounded-sm px-1 font-normal tabular-nums">
          {{ count }}
        </Badge>
      </Button>
      <Button v-if="canClear" variant="outline" size="icon" :title="t('Clear Filters')" @click="clearEverything">
        <X />
      </Button>
    </ButtonGroup>

    <Popover :open="isFilterOpen" @update:open="(v: boolean) => { isFilterOpen = v }">
      <PopoverAnchor :reference="filterAnchorEl ?? undefined" />
      <PopoverContent
        class="w-[min(560px,calc(100vw-2rem))]" align="start"
        @pointer-down-outside="keepOpenForLinkDropdown"
        @focus-outside="keepOpenForLinkDropdown"
      >
        <Select v-if="groups && filterableFields.length" v-model="draft.match">
          <SelectTrigger class="mb-2 w-auto" :aria-label="t('How conditions combine')"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem v-for="m in MATCHES" :key="m.value" :value="m.value">{{ t(m.label) }}</SelectItem>
          </SelectContent>
        </Select>

        <div class="-m-1 flex max-h-80 flex-col gap-2 overflow-y-auto p-1">
          <template v-for="(item, i) in draft.items" :key="i">
            <div v-if="isDraftGroup(item)" class="flex flex-col gap-2 rounded-md border p-2">
              <div class="flex items-center justify-between gap-2">
                <Select v-model="item.match">
                  <SelectTrigger class="w-auto" :aria-label="t('How conditions combine')"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem v-for="m in MATCHES" :key="m.value" :value="m.value">{{ t(m.label) }}</SelectItem>
                  </SelectContent>
                </Select>
                <Button variant="ghost" size="icon" class="text-muted-foreground hover:text-destructive" :aria-label="t('Remove the group')" @click="draft.items.splice(i, 1)">
                  <X />
                </Button>
              </div>
              <FilterConditionRow
                v-for="(row, r) in item.rows" :key="r"
                :model-value="row" :fields="filterableFields"
                @update:model-value="item.rows[r] = $event" @submit="applyDraft"
              >
                <Button variant="ghost" size="icon" class="shrink-0 text-muted-foreground hover:text-destructive" :aria-label="t('Remove')" @click="removeRow(item, r, i)">
                  <X />
                </Button>
              </FilterConditionRow>
              <div v-for="(inner, n) in item.nested" :key="`nested-${n}`" class="flex items-center justify-between gap-2 text-sm">
                <span class="min-w-0 truncate">{{ filterText(inner, t, fields) }}</span>
                <Button variant="ghost" size="icon" class="shrink-0 text-muted-foreground hover:text-destructive" :aria-label="t('Remove')" @click="item.nested.splice(n, 1)">
                  <X />
                </Button>
              </div>
              <Button variant="ghost" size="sm" class="self-start text-muted-foreground" @click="item.rows.push(emptyRow())">
                <Plus />
                {{ t('Add a Filter') }}
              </Button>
            </div>
            <FilterConditionRow
              v-else
              :model-value="item" :fields="filterableFields"
              @update:model-value="draft.items[i] = $event" @submit="applyDraft"
            >
              <Button variant="ghost" size="icon" class="shrink-0 text-muted-foreground hover:text-destructive" :aria-label="t('Remove')" @click="draft.items.splice(i, 1)">
                <X />
              </Button>
            </FilterConditionRow>
          </template>

          <p v-if="!filterableFields.length" class="text-sm text-muted-foreground">
            {{ t('No fields available') }}
          </p>
        </div>

        <div v-if="filterableFields.length" class="mt-2 flex flex-wrap gap-1">
          <Button variant="ghost" size="sm" class="text-muted-foreground" @click="draft.items.push(emptyRow())">
            <Plus />
            {{ t('Add a Filter') }}
          </Button>
          <Button v-if="groups" variant="ghost" size="sm" class="text-muted-foreground" @click="addGroup">
            <Plus />
            {{ t('Add a Group') }}
          </Button>
        </div>

        <!-- Saved presets -->
        <template v-if="doctype && shownPresets.length">
          <Separator class="my-2" />
          <p class="mb-2 text-sm text-muted-foreground">{{ t('Saved filters') }}</p>
          <div class="flex flex-wrap gap-1">
            <Badge
              v-for="preset in shownPresets" :key="preset.name"
              variant="outline" class="cursor-pointer hover:bg-accent" :class="preset.mine && !preset.standard && 'pr-1'"
              :title="preset.standard ? t('Filter from the app') : preset.shared_with !== 'Nobody' ? t('Shared filter') : undefined"
              @click="applyPreset(preset)"
            >
              <Package v-if="preset.standard" class="text-muted-foreground" />
              <Users v-else-if="preset.shared_with !== 'Nobody'" class="text-muted-foreground" />
              {{ preset.title }}
              <button v-if="preset.mine && !preset.standard" type="button" class="hover:text-destructive" :aria-label="t('Remove')" @click.stop="deletePreset(preset)">
                <X />
              </button>
            </Badge>
          </div>
        </template>

        <Separator class="my-3" />

        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-1">
            <Button variant="ghost" class="text-muted-foreground" @click="clearAll">
              {{ t('Clear Filters') }}
            </Button>
            <template v-if="doctype">
              <template v-if="showSaveName">
                <Input
                  v-model="presetNameInput"
                  class="w-36"
                  :placeholder="t('Preset name')"
                  autofocus
                  @keydown="(e: KeyboardEvent) => { if (e.key === 'Enter') savePreset(); else if (e.key === 'Escape') showSaveName = false }"
                />
                <Select v-model="presetSharing">
                  <SelectTrigger class="w-36" :aria-label="t('Shared with')"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="Nobody">{{ t('Only me') }}</SelectItem>
                    <SelectItem v-if="myRoles.length" value="Roles">{{ t('My roles…') }}</SelectItem>
                    <SelectItem value="Everyone">{{ t('Everyone') }}</SelectItem>
                  </SelectContent>
                </Select>
                <Button @click="savePreset">OK</Button>
                <Button variant="ghost" size="icon" :aria-label="t('Cancel')" @click="showSaveName = false">
                  <X />
                </Button>
              </template>
              <Button v-else variant="ghost" size="icon" class="text-muted-foreground" :title="t('Save as preset')" :aria-label="t('Save as preset')" @click="showSaveName = true">
                <Bookmark />
              </Button>
            </template>
          </div>
          <Button class="ml-auto" @click="applyDraft">
            {{ t('Apply Filters') }}
          </Button>
        </div>
        <div v-if="showSaveName && presetSharing === 'Roles'" class="mt-2 flex flex-wrap gap-x-4 gap-y-2">
          <label v-for="role in myRoles" :key="role" class="flex items-center gap-2 text-sm">
            <Checkbox :model-value="presetRoles.includes(role)" @update:model-value="toggleRole(role, !!$event)" />
            {{ role }}
          </label>
        </div>
      </PopoverContent>
    </Popover>
  </div>
</template>
