<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { ref, computed, watch, provide } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useQueryClient } from '@tanstack/vue-query'
import { docsApi } from '@/core/api/docs'
import { conditionsOf } from '@/core/filterGroups'
import { MULTI_VALUE_OPS, NO_VALUE_OPS } from '@/core/filterOps'
import { useDocTypeListData } from '@/core/composables/useDocTypeListData'
import { useListRouteSync } from '@/core/composables/useListRouteSync'
import { useListActions } from '@/core/composables/useListActions'
import { useListMapMenuItems } from '@/core/composables/useListMapMenuItems'
import { useDocTypeStore } from '@/stores/doctype'
import { useAuthStore } from '@/stores/auth'
import { useWebSocket } from '@/core/composables/useWebSocket'
import { useNotifications } from '@/core/composables/useNotifications'
import { COLUMN_LAYOUT, useColumnLayout } from '@/core/composables/useColumnLayout'
import { systemListFields, useListColumns } from '@/core/composables/useListColumns'
import { resolveUserNames } from '@/core/users'
import { useListViewState } from '@/core/composables/useListViewState'
import { useListSearch, SEARCH_DEBOUNCE_MS } from '@/core/composables/useListSearch'
import { useGrouping } from '@/core/composables/useGrouping'
import { useListClientScripts } from '@/core/composables/useListClientScripts'
import { useQuickFilters } from '@/core/composables/useQuickFilters'
import { buildQuickFiltersFromFields, applyFieldSelection, withAsOfDateFilter } from '@/core/quickFilters'
import { useQuickFilterPrefs } from '@/core/composables/useQuickFilterPrefs'
import { useDebounce } from '@/core/composables/useDebounce'
import { useFormTour } from '@/core/composables/useFormTour'
import { useBulkDeleteProgress } from '@/core/composables/useBulkDeleteProgress'
import { useListSelection } from '@/core/composables/useListSelection'
import type { DocType, QuickFilter } from '@/types'
import { getRegisteredViews, getViewDef } from '@/core/viewRegistry'
import { useDialog } from '@/core/composables/useDialog'
import { useToast } from '@/core/composables/useToast'
import { viewSettingsApi } from '@/core/api/viewSettings'
import { setPageTitle } from '@/core/composables/usePageTitle'
import QuickEntryDialog from '@/components/views/QuickEntryDialog.vue'
import FormTour from '@/components/views/form/FormTour.vue'
import BulkActionDialogs from '@/components/views/BulkActionDialogs.vue'
import ListHeader from '@/components/views/list/ListHeader.vue'
import AppBreadcrumb from '@/components/app/AppBreadcrumb.vue'
import QuickFilterSettingsDialog from '@/components/views/list/QuickFilterSettingsDialog.vue'
import DocTypeToolbar from '@/components/views/DocTypeToolbar.vue'
import ListViewRouter from '@/components/views/list/ListViewRouter.vue'
import ListPagination from '@/components/views/ListPagination.vue'
import { docUrl } from '@/core/workspaceUrl'
import { rolePermissions } from '@/core/permissions'
import { getExporters } from '@/core/io/exporters/registry'
import { LIST_BULK_UI, type BulkRequest } from '@/core/composables/useListBulkUi'
import { LIST_FILTER_RESET } from '@/core/composables/useListFilterReset'
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog'
import { Progress } from '@/components/ui/progress'
import { getFieldDef, hasTrait } from '@/core/fieldRegistry'

// The parent keys this component by doctype, so `props.doctype` is fixed for
// its lifetime and composables take it as a plain string.
const props = defineProps<{ doctype: string; workspace?: string }>()
const workspace = computed(() => props.workspace ?? 'grunt')

const { t } = useI18n()
const router = useRouter()
const route = useRoute()
const dtStore = useDocTypeStore()
const auth = useAuthStore()
const queryClient = useQueryClient()
const toast = useToast()
const dialog = useDialog()
const { onUserEvent, offUserEvent } = useNotifications()

const invalidateList = () => queryClient.invalidateQueries({ queryKey: ['documents', props.doctype] })
useWebSocket(`/api/v1/ws/${props.doctype}`).onEvent('doc_change', invalidateList)

const dt = ref<DocType | null>(null)
const page = ref(1)
// Bumped by the header's Refresh button - views with their own local fetch
// (tree/calendar/kanban) watch this to refetch; query-based views already
// refetch from invalidateQueries and ignore it.
const refreshKey = ref(0)
const showQuickEntry = ref(false)
const showQuickFilterDialog = ref(false)
// Bulk dialogs (BulkActionDialogs) listview.bulk_edit() / bulk_delete() / fast_delete() open.
const bulkRequest = ref<BulkRequest>(null)

const { viewMode, sortKey, sortOrder, groupBy, activeFilters, quickFilterValues, search, perPage } = useListViewState(props.doctype)
const { inlineSearch, debouncedSearch, resetSearch } = useListSearch(page, search)

const viewDef = computed(() => getViewDef(viewMode.value))
// Views like kanban fill the viewport and scroll their own regions: bound the
// page to the viewport so their scrollbars stay in view, and drop the shared
// pager (they load their own data, not one page at a time).
const ownScrollView = computed(() => viewDef.value?.managesOwnScroll ?? false)
// Page is bounded to the viewport; the view scrolls inside it (pager may still show).
const boundedView = computed(() => ownScrollView.value || (viewDef.value?.fillsViewport ?? false))
const ownToolbar = computed(() => viewDef.value?.ownToolbar ?? false)

// Quick filters: admin defaults (fields flagged in_quick_filter), optionally
// replaced by the user's personal field selection.
const quickFilterPrefs = useQuickFilterPrefs(props.doctype)
const quickFilterDefs = computed<QuickFilter[]>(() => {
  if (!dt.value) return []
  const adminDefaults = buildQuickFiltersFromFields(dt.value.fields)
  const personalFields = quickFilterPrefs.selectedFields.value
  const merged = personalFields === null
    ? adminDefaults
    : applyFieldSelection(personalFields, adminDefaults, dt.value.fields)
  return withAsOfDateFilter(merged, dt.value, t('As of date'))
})
const { rawQuickFilters, setQuickFilterValue, setQuickFilters } = useQuickFilters(quickFilterDefs, 'list', quickFilterValues)
// The longest debounce among local-mode filters active in the list scope.
const quickFilterDebounceMs = computed(() =>
  quickFilterDefs.value
    .filter(ff => ff.enabled_in.includes('list') && ff.on_change.mode !== 'external')
    .reduce((max, ff) => Math.max(max, ff.on_change.debounce_ms ?? 0), 0),
)
const debouncedQuickFilters = useDebounce(rawQuickFilters, quickFilterDebounceMs)

const {
  selectedIds,
  isSelected,
  toggle: toggleSelection,
  toggleAll,
  setSelected,
  clear: clearSelection,
  count: selectionCount,
} = useListSelection()

const colState = useListColumns(
  props.doctype,
  () => (dt.value ? [...dt.value.fields, ...systemListFields()] : []),
  () => dt.value?.title_field,
  () => dt.value?.list_columns,
)
const columnLayout = useColumnLayout(props.doctype)
provide(COLUMN_LAYOUT, columnLayout)

// "Save as default for all": the current columns, sort, view and quick filters
// become the DocType's own (exported with the app in developer mode); the
// user's own settings are dropped, so they see the new defaults.
async function saveListDefaults() {
  try {
    await viewSettingsApi.saveListDefaults(props.doctype, {
      columns: colState.visibleKeys.value,
      ...(sortKey.value && { sort_field: sortKey.value, sort_order: sortOrder.value }),
      default_view: viewMode.value,
      ...(quickFilterPrefs.selectedFields.value && { quick_filters: quickFilterPrefs.selectedFields.value }),
    })
    dtStore.invalidate(props.doctype)
    dt.value = await dtStore.get(props.doctype)
    colState.resetCols()
    quickFilterPrefs.reset()
    applySort('')
    toast.success(t('Saved as the default for everyone'))
  } catch {
    toast.error(t('Could not save the defaults'))
  }
}

const { data, isLoading, isFetching, meta, rows, exportCtx } = useDocTypeListData({
  doctype: props.doctype,
  page,
  perPage,
  debouncedSearch,
  sortKey,
  sortOrder,
  groupBy,
  activeFilters,
  debouncedQuickFilters,
  visibleKeys: colState.visibleKeys,
  visibleColumns: colState.visibleColumns,
  dt,
})

// List tours (FormTour, view «List») - once the DocType and the first rows are in.
const tour = useFormTour(props.doctype, computed(() => !!dt.value && !isLoading.value), 'List')

const {
  actions: listActions,
  runListClientSetup,
  runQuickFilterOnChange,
} = useListClientScripts({
  doctype: props.doctype,
  activeFilters,
  quickFilterValues,
  setQuickFilterValue,
  setQuickFilters,
  page,
  queryClient,
  dialog,
  toast,
  state: () => {
    const roles = auth.user?.roles ?? []
    return {
      perm: rolePermissions(dt.value, roles),
      selected: selectedIds.value,
      isFetching: isFetching.value,
      exporters: getExporters().map((e) => ({ id: e.id, label: t(e.label) })),
      canExport: !!exportCtx.value,
      filters: activeFilters.value,
      hasTours: tour.hasTours.value,
    }
  },
  ui: {
    newDoc: () => {
      if (dt.value?.quick_entry) showQuickEntry.value = true
      else router.push(docUrl(props.doctype, 'new', props.workspace))
    },
    bulkEdit: () => { bulkRequest.value = 'edit' },
    bulkDelete: () => { bulkRequest.value = 'delete' },
    fastDelete: () => { bulkRequest.value = 'fast-delete' },
    exportWith: (exporterId) => {
      const exporter = getExporters().find((e) => e.id === exporterId)
      if (exporter && exportCtx.value) void exporter.export(exportCtx.value)
    },
    customizeQuickFilters: () => { showQuickFilterDialog.value = true },
    startTour: (name) => tour.start(name),
    createReport: () => {
      router.push({
        name: 'report-builder',
        params: { workspaceName: workspace.value },
        query: { doctype: props.doctype },
      })
    },
    reloadMeta: async () => {
      dtStore.invalidate(props.doctype)
      dt.value = await dtStore.get(props.doctype)
    },
    refreshed: () => { refreshKey.value++ },
  },
})

provide(LIST_BULK_UI, { request: bulkRequest })
provide(LIST_FILTER_RESET, {
  active: computed(() =>
    !!inlineSearch.value
    || activeFilters.value.length > 0
    || Object.values(quickFilterValues.value).some(Boolean),
  ),
  clear: () => {
    resetSearch()
    activeFilters.value = []
    quickFilterValues.value = {}
  },
})

// Fire the client-script on_change hook for every quick filter whose value changed.
watch(quickFilterValues, (next, prev = {}) => {
  const viewScope = viewMode.value === 'tree' ? 'tree' : 'list'
  for (const id of new Set([...Object.keys(prev), ...Object.keys(next)])) {
    const value = String(next[id] ?? '')
    const previousValue = String(prev[id] ?? '')
    if (value === previousValue) continue
    const def = quickFilterDefs.value.find(ff => ff.id === id)
    runQuickFilterOnChange({
      id,
      value,
      previousValue,
      fieldname: def?.field,
      operator: def?.operator,
      source: def?.on_change?.source,
      viewScope,
    })
  }
})

// Any change to the result set (sort, filters, search, page size, grouping) resets
// to page 1 - but not while the list hydrates: a page restored from `?page=` (e.g.
// coming back from a document) belongs to the state restored with it, and that
// state settles in steps (doctype meta, URL filters, debounced search/quick filters).
let hydrated = false
watch(
  [sortKey, sortOrder, groupBy, perPage, debouncedSearch,
    () => JSON.stringify(activeFilters.value),
    () => JSON.stringify(debouncedQuickFilters.value)],
  () => { if (hydrated) page.value = 1 },
)

const { applyRouteState, setGroupByInRoute, applySort } = useListRouteSync({
  route,
  router,
  viewMode,
  groupBy,
  sortKey,
  sortOrder,
  activeFilters,
  quickFilterValues,
  search: inlineSearch,
  debouncedSearch,
  page,
  validViews: getRegisteredViews().map((d) => d.type),
  getDefaultView: () => dt.value?.default_view ?? 'list',
  dt,
})

// Link filters that arrive from the URL carry only the id - fetch the linked
// record's title for the filter chip. Values in flight are skipped so the deep
// watcher, re-fired by our own displayValue writes, doesn't refetch them.
const resolvingTitles = new Set<string>()
async function resolveLinkFilterTitles() {
  if (!dt.value) return
  const fieldByName = new Map([...systemListFields(), ...dt.value.fields].map(f => [f.fieldname, f]))
  await Promise.all(conditionsOf(activeFilters.value).map(async (f) => {
    if (f.displayValue || !f.value || MULTI_VALUE_OPS.includes(f.op) || f.op in NO_VALUE_OPS) return
    const field = fieldByName.get(f.fieldname)
    const linkLike = field && (hasTrait(field.fieldtype, 'link') || getFieldDef(field.fieldtype)?.quick_filter === 'link')
    if (!field || !linkLike || !field.options) return
    const key = `${field.options}\0${f.value}`
    if (resolvingTitles.has(key)) return
    resolvingTitles.add(key)
    try {
      if (field.options === 'User') {
        // Other people's User rows aren't readable - the user directory is.
        f.displayValue = (await resolveUserNames([String(f.value)]))[String(f.value)]
        return
      }
      const [linkDt, doc] = await Promise.all([
        dtStore.get(field.options),
        docsApi.get(field.options, String(f.value)),
      ])
      const title = linkDt.title_field ? doc[linkDt.title_field] : null
      f.displayValue = String(title || doc.name || f.value)
    } catch (e) {
      console.error('Failed to resolve filter title', e)
    } finally {
      resolvingTitles.delete(key)
    }
  }))
}
watch(activeFilters, resolveLinkFilterTitles, { deep: true })
watch(dt, resolveLinkFilterTitles)

const { loadAllIds, bulkUpdate, inlineUpdate } = useListActions({
  doctype: props.doctype,
  selectedIds,
  debouncedSearch,
  activeFilters,
  quickFilters: debouncedQuickFilters,
  clearSelection,
  queryClient,
})

const { registerMapMenuItems, unregisterMapMenuItems } = useListMapMenuItems(listActions)

const {
  collapsedGroups,
  groupableFields,
  groupedRows,
  groupByField,
  setGroupBy: baseSetGroupBy,
} = useGrouping({ dt, rows, groupBy, page })

function setGroupBy(field: string | null) {
  baseSetGroupBy(field)
  setGroupByInRoute(field)
}

function toggleGroup(key: string) {
  const groups = collapsedGroups.value
  if (!groups.delete(key)) groups.add(key)
}

const { deleteProgress, bulkDelete, bulkFastDelete } = useBulkDeleteProgress({
  doctype: props.doctype,
  metaTotal: computed(() => meta.value?.total ?? 0),
  selectedIds,
  activeFilters,
  quickFilters: debouncedQuickFilters,
  debouncedSearch,
  clearSelection,
  queryClient,
  onUserEvent,
  offUserEvent,
})
/** «Select all N»: the ids of every matching document, up to SELECT_ALL_LIMIT. */
async function selectAllDocuments() {
  const { ids, total } = await loadAllIds()
  setSelected(ids)
  if (total > ids.length) {
    toast.warning(t('Selected the first {n} of {total} records - narrow the filter to select the rest.', {
      n: String(ids.length), total: String(total),
    }))
  }
}

const deletePercent = computed(() => {
  const { done, total } = deleteProgress.value
  return total ? Math.round(done / total * 100) : 0
})

function navigateToDoc(row: Record<string, unknown>) {
  const docId = row.id ?? row.name
  if (docId == null || String(docId).trim() === '') return
  // Optimistically mark the row seen so it dims on return - the server records
  // it for real via the form's after_read hook (track_seen).
  const seen = row._seen
  const me = auth.user?.id
  if (Array.isArray(seen) && me && !seen.includes(me)) {
    row._seen = [...seen, me]
  }
  router.push(docUrl(props.doctype, docId, props.workspace))
}

void (async () => {
  dt.value = await dtStore.get(props.doctype)
  setPageTitle(dt.value?.label || props.doctype)
  applyRouteState()
  await runListClientSetup()
  // Let the debounced search / quick filters restored above land before user
  // changes start resetting the page.
  setTimeout(() => { hydrated = true }, Math.max(quickFilterDebounceMs.value, SEARCH_DEBOUNCE_MS) + 50)
})()
</script>

<template>
  <div
    class="flex flex-1 flex-col gap-3 p-4 sm:p-5 lg:p-6 animate-in fade-in duration-500"
    :class="boundedView && ['h-full overflow-hidden', ownScrollView ? 'pb-0' : 'pb-2 sm:pb-2 lg:pb-2']"
  >
    <AppBreadcrumb :workspace-name="workspace" :doctype="doctype" :count="meta?.total ?? null">
      <template #actions>
        <ListHeader
          v-model:view-mode="viewMode"
          :doctype="doctype"
          :dt="dt"
          :actions="listActions"
          :selection="{ count: selectionCount, total: meta?.total, pageCount: rows.length }"
          @select-all="selectAllDocuments"
          @clear-selection="clearSelection"
        />
      </template>
    </AppBreadcrumb>

    <DocTypeToolbar
      v-if="!ownToolbar"
      v-model:view-mode="viewMode"
      v-model:inline-search="inlineSearch"
      v-model:active-filters="activeFilters"
      v-model:quick-filter-values="quickFilterValues"
      :dt="dt"
      :doctype="doctype"
      :quick-filter-defs="quickFilterDefs"
      :view-extras="{
        columns: colState,
        groupableFields,
        groupBy,
        groupByField,
        sortKey,
        sortOrder,
        sortableColumns: colState.allAvailableColumns.value,
        layout: columnLayout,
        defaultSortKey: dt?.sort_field || 'modified_at',
        defaultSortOrder: dt?.sort_field ? (dt.sort_order ?? 'desc') : 'desc',
        saveDefaults: auth.hasPerm('grunt.manage_doctypes') ? saveListDefaults : undefined,
      }"
      @update:group-by="setGroupBy"
      @sort="applySort"
    />

    <div class="flex min-h-0 min-w-0 flex-1 flex-col gap-3" :class="boundedView && 'overflow-hidden'">
      <ListViewRouter
        v-if="dt"
        v-model:quick-filter-values="quickFilterValues"
        :view-mode="viewMode"
        :dt="dt"
        :workspace="workspace"
        :doctype="doctype"
        :rows="rows"
        :fields="dt.fields"
        :columns="colState.visibleColumns.value"
        :meta="meta"
        :is-loading="isLoading"
        :has-data="!!data"
        :selection-count="selectionCount"
        :selection="{ selectedIds, isSelected, toggle: toggleSelection, toggleAll }"
        :image-field="dt.image_field ?? undefined"
        :group-by="groupBy"
        :grouped-rows="groupedRows"
        :collapsed-groups="collapsedGroups"
        :group-by-field="groupByField"
        :sort-key="sortKey"
        :sort-order="sortOrder"
        :per-page="perPage"
        :search="debouncedSearch || undefined"
        :active-filters="activeFilters"
        :quick-filter-defs="quickFilterDefs"
        :refresh-key="refreshKey"
        @page="page = $event"
        @set-per-page="perPage = $event"
        @sort="applySort"
        @row-click="navigateToDoc"
        @inline-update="inlineUpdate"
        @toggle-group="toggleGroup"
        @register-menu-items="registerMapMenuItems"
        @unregister-menu-items="unregisterMapMenuItems"
      />

      <ListPagination
        v-if="!ownScrollView && meta && (rows.length > 0 || page > 1)"
        class="shrink-0"
        v-model:per-page="perPage"
        :page="meta.page"
        :pages="meta.pages"
        :total="meta.total"
        :selected-count="selectionCount"
        :show-per-page="!groupBy"
        @update:page="page = $event"
      />
    </div>

    <BulkActionDialogs
      :count="selectionCount"
      :total="meta?.total"
      :editable-fields="dt?.fields"
      :doctype="doctype"
      :selected-ids="selectedIds"
      @update="bulkUpdate"
      @delete="bulkDelete"
      @fast-delete="bulkFastDelete"
    />

    <QuickEntryDialog
      v-if="showQuickEntry && dt"
      :dt="dt"
      :workspace="workspace"
      mode="list"
      @close="showQuickEntry = false"
      @saved="invalidateList"
    />

    <Dialog v-if="deleteProgress" :open="deleteProgress.active">
      <DialogContent class="max-w-sm p-6" :show-close-button="false">
        <DialogTitle class="sr-only">{{ t('Deleting records') }}</DialogTitle>
        <div class="flex flex-col gap-4 py-2">
          <div class="flex items-center gap-3">
            <div class="size-5 shrink-0 rounded-full border-2 border-destructive/20 border-t-destructive animate-spin" />
            <p class="font-medium text-foreground">{{ t('Deleting records…') }}</p>
          </div>
          <div class="flex flex-col gap-1.5">
            <Progress :model-value="deletePercent" class="h-2 *:data-[slot=progress-indicator]:bg-destructive" />
            <div class="flex justify-between text-muted-foreground tabular-nums">
              <span>{{ deleteProgress.done }} / {{ deleteProgress.total }}</span>
              <span>{{ deletePercent }}%</span>
            </div>
          </div>
          <p v-if="deleteProgress.errors > 0" class="text-destructive">
            {{ t('Errors: {n}', { n: String(deleteProgress.errors) }) }}
          </p>
        </div>
      </DialogContent>
    </Dialog>

    <FormTour v-if="tour.active.value" :key="tour.active.value.name" :tour="tour.active.value" view="List"
      @close="tour.finish" />

    <QuickFilterSettingsDialog
      v-if="dt"
      v-model:open="showQuickFilterDialog"
      :dt="dt"
      :current-fields="quickFilterDefs.map((ff) => ff.field)"
      @save="quickFilterPrefs.setSelection($event)"
      @reset="quickFilterPrefs.reset()"
    />
  </div>
</template>
