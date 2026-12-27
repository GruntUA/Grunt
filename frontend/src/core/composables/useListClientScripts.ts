import { ref } from 'vue'
import type { Ref } from 'vue'
import type { QueryClient } from '@tanstack/vue-query'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { createActionRegistry } from '@/core/actions'
import type { useDialog } from '@/core/composables/useDialog'
import type { useToast } from '@/core/composables/useToast'
import {
  createListViewProxy,
  createGruntProxy,
  executeListSetup,
  executeListQuickFilterOnChange,
  type ListQuickFilterChange,
  type ListViewProxy,
  type ListViewState,
  type GruntProxy,
} from '@/core/scripting/executor'
import type { ScriptFilter } from '@/core/scripting/types'
import { normalizeFilters } from '@/core/filterGroups'
import type { ListFilter } from '@/types'

function scriptFilter(f: ScriptFilter): ListFilter {
  if ('items' in f) return { match: f.match, items: f.items.map(scriptFilter) }
  return {
    fieldname: f.fieldname,
    label: f.label ?? f.fieldname,
    fieldtype: f.fieldtype,
    op: f.op,
    value: f.value,
    displayValue: f.displayValue,
  }
}

interface UseListClientScriptsParams {
  doctype: string
  activeFilters: Ref<ListFilter[]>
  quickFilterValues: Ref<Record<string, string>>
  setQuickFilterValue: (id: string, value: string) => void
  setQuickFilters: (values: Record<string, string>) => void
  page: Ref<number>
  queryClient: QueryClient
  dialog: ReturnType<typeof useDialog>
  toast: ReturnType<typeof useToast>
  /** Live list state behind listview.perm / selected / … */
  state: () => ListViewState
  /** Flows the standard actions (global_list.js) open. */
  ui: {
    newDoc: () => void
    bulkEdit: () => void
    bulkDelete: () => void
    fastDelete: () => void
    exportWith: (exporterId: string) => void
    customizeQuickFilters: () => void
    createReport: () => void
    /** Start a tour of the list (FormTour, view «List»). */
    startTour: (name?: string) => void
    /** Re-fetch the DocType definition from the server. */
    reloadMeta: () => Promise<void>
    /** After a refresh - views that fetch on their own (tree, calendar…) reload too. */
    refreshed?: () => void
  }
}

export function useListClientScripts(params: UseListClientScriptsParams) {
  const router = useRouter()
  const { t } = useI18n()
  const listviewProxy = ref<ListViewProxy | null>(null)
  const gruntProxy = ref<GruntProxy | null>(null)

  // Every button / menu item / bulk action of the list (core/actions.ts) -
  // filled by global_list.js, the DocType's script and ClientScripts.
  const actions = createActionRegistry<ListViewProxy>(() => listviewProxy.value!, {
    confirm: (message) => params.dialog.confirm(message),
    translate: (label) => t(label),
  })

  async function runListClientSetup() {
    const gp = createGruntProxy({
      msgprint: (msgOrOpts) =>
        params.dialog.msgprint(
          typeof msgOrOpts === 'string'
            ? msgOrOpts
            : {
                message: msgOrOpts.message,
                title: msgOrOpts.title,
                indicator: msgOrOpts.indicator,
              },
        ),
      confirm: (msg, title) => params.dialog.confirm(msg, title),
      showAlert: (msg, type) => {
        if (type === 'error') params.toast.error(msg)
        else if (type === 'success') params.toast.success(msg)
        else if (type === 'warning') params.toast.warning(msg)
        else params.toast.info(msg)
      },
      prompt: (labelOrOpts, title) => params.dialog.prompt(labelOrOpts, title),
      warn: (title, message, primaryLabel) => params.dialog.warn(title, message, primaryLabel),
      form: (opts) => params.dialog.form(opts),
      select: (opts) => params.dialog.select(opts),
      showProgress: (title, count, total, description) =>
        params.dialog.progress(title, count, total, description),
      component: (opts) => params.dialog.component(opts),
      navigateTo: (href, inNewTab) => {
        if (inNewTab) {
          window.open(href, '_blank')
          return
        }
        router.push(href)
      },
    })

    const lv = createListViewProxy(params.doctype, {
      state: params.state,
      async refresh(options) {
        if (options?.meta) await params.ui.reloadMeta()
        await params.queryClient.invalidateQueries({ queryKey: ['documents', params.doctype] })
        params.ui.refreshed?.()
      },
      newDoc: params.ui.newDoc,
      bulkEdit: params.ui.bulkEdit,
      bulkDelete: params.ui.bulkDelete,
      fastDelete: params.ui.fastDelete,
      exportWith: params.ui.exportWith,
      customizeQuickFilters: params.ui.customizeQuickFilters,
      createReport: params.ui.createReport,
      startTour: params.ui.startTour,
      setFilters(filters) {
        params.activeFilters.value = normalizeFilters(filters.map(scriptFilter))
        params.page.value = 1
      },
      setQuickFilterValue(id, value) {
        params.setQuickFilterValue(id, value)
      },
      setQuickFilters(values) {
        params.setQuickFilters(values)
      },
    }, actions)

    listviewProxy.value = lv
    gruntProxy.value = gp
    actions.clear()
    await executeListSetup(params.doctype, lv, gp)
  }

  async function runQuickFilterOnChange(change: ListQuickFilterChange) {
    if (!listviewProxy.value || !gruntProxy.value) return
    await executeListQuickFilterOnChange(
      params.doctype,
      listviewProxy.value,
      gruntProxy.value,
      change,
    )
  }

  return {
    actions,
    runListClientSetup,
    runQuickFilterOnChange,
  }
}
