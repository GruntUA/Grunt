/**
 * useFormController - unified form lifecycle facade.
 *
 * Orchestrates document loading, dirty-state tracking, client-script execution,
 * field validation, saving, navigation guards, real-time sync, presence,
 * version control, and quick-entry link creation behind a single composable
 * surface. Consumers only wire up their domain-specific callbacks (e.g. toasts,
 * router) instead of reaching into eight separate composables.
 */
import { computed, onMounted, provide, ref, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'

import { useDocTypeStore } from '@/stores/doctype'
import { useAuthStore } from '@/stores/auth'
import { useDocument } from '@/core/composables/useDocument'
import { useFormDraft } from '@/core/composables/useFormDraft'
import { onceLoaded } from '@/core/composables/onceLoaded'
import { useToast } from '@/core/composables/useToast'
import { useDialog } from '@/core/composables/useDialog'
import { useWebSocket } from '@/core/composables/useWebSocket'
import { usePresence } from '@/core/composables/usePresence'
import { useClientScripts } from '@/core/composables/useClientScripts'
import { useDocActions } from '@/core/composables/useDocActions'
import { useLinkCreate } from '@/core/composables/useLinkCreate'
import { useFetchFrom } from '@/core/composables/useFetchFrom'
import { useQueryClient } from '@tanstack/vue-query'

import { useFormValidation } from './useFormValidation'
import { useFormTour } from './useFormTour'
import { useFormDocWatcher } from './useFormDocWatcher'
import { useFormNavigation } from './useFormNavigation'
import { useFormSave } from './useFormSave'
import { useFormInitialization } from './useFormInitialization'
import { useFormActions } from './useFormActions'
import { useFormLinkCreation } from './useFormLinkCreation'
import { useFormDocumentView } from './useFormDocumentView'
import { useActiveForm } from '@/core/activeForm'
import { useActionShortcuts } from './useActionShortcuts'

import type { DocType } from '@/types'
import { docUrl } from '@/core/workspaceUrl'
import { formEditableFields, formPermissions, formReadonlyFields } from '@/core/permissions'
import { docsApi } from '@/core/api/docs'
import type { WorkflowTransition } from '@/core/scripting/executor'
import { getLayoutTypeSet } from '@/core/fieldRegistry'
import i18n from '@/plugins/i18n'

const t = (key: string, params: Record<string, unknown> = {}): string => i18n.global.t(key, params)

// Public interface

export interface UseFormControllerOptions {
  /** The machine-name of the DocType being edited. */
  doctype: string
  /** The document ID being edited, or null for a new (unsaved) document. */
  id: string | null
  /** Optional workspace prefix for URL generation. */
  workspace?: string
}

export interface UseFormControllerEmits {
  /** Called once an existing document has loaded so callers can track it. */
  onLoaded?: (payload: { doctype: string; id: string; title: string }) => void
  /** Called when an existing document fails to load (e.g. deleted). */
  onNotFound?: (payload: { doctype: string; id: string }) => void
}

// Composable

export function useFormController(
  options: UseFormControllerOptions,
  emits: UseFormControllerEmits = {},
) {
  const { doctype, id, workspace } = options

  const router = useRouter()
  const route = useRoute()
  const dtStore = useDocTypeStore()
  const toast = useToast()
  const queryClient = useQueryClient()

  // DocType metadata
  const dt = ref<DocType | null>(null)

  // Document data + CRUD primitives
  const { document, form, isLoading, isError, isDirty, isSaving, save, reload: reloadDocument, remove, rename, markClean } =
    useDocument(doctype, id)

  // Form tours (FormTour): started from ?tour=, automatically, or the form's menu
  const tour = useFormTour(doctype, computed(() => !!dt.value && !isLoading.value))

  // Unsaved-changes draft (survives accidental reload/close)
  const { pendingDraft, checkForDraft, restoreDraft, discardDraft } = useFormDraft({
    doctype,
    id,
    form,
    isDirty,
  })

  // Active tab - synced to URL query (?tab=...)
  const activeTab = computed<string>({
    get: () => (route.query.tab as string) || '',
    set: (val) => {
      void router.replace({ query: { ...route.query, tab: val || undefined } })
    },
  })

  // Real-time WebSocket + presence
  const wsUrl = computed(() => (id ? `/api/v1/ws/${encodeURIComponent(doctype)}/${encodeURIComponent(id)}` : null))
  const docWs = useWebSocket(wsUrl)
  const { lastMessage } = docWs
  const { users: presenceUsers, fieldLocks, focusField, blurField } = usePresence(docWs)

  // Client scripts
  // Deferred reference so the save handler can call itself via client scripts.
  let _saveHandler: (() => Promise<void>) | null = null

  // Dialogs / panels the standard actions (global_form.js) open.
  const showRenameDialog = ref(false)
  const showShareDialog = ref(false)
  const showLinksDialog = ref(false)
  const showActivityLog = ref(true)

  // Workflow: the transitions allowed now, and the one waiting for its prompt fields.
  const transitions = ref<WorkflowTransition[]>([])
  const pendingTransition = ref<WorkflowTransition | null>(null)
  const transitionError = ref<string | null>(null)
  const transitionBusy = ref(false)

  // Meta + document straight from the server («Оновити», frm.reload({ meta: true })).
  async function reload(opts: { meta?: boolean } = {}) {
    if (opts.meta) {
      dtStore.invalidate(doctype)
      dt.value = await dtStore.get(doctype)
    }
    if (id) await reloadStored()
  }

  /** Explicit: the stored copy replaces unsaved edits too (the watcher in
   *  useDocument keeps them on a background refetch) - and the offer to
   *  restore their draft, which would bring them back over it. */
  async function reloadStored() {
    await reloadDocument()
    pendingDraft.value = null
  }

  const LAYOUT_TYPES = getLayoutTypeSet()
  const auth = useAuthStore()
  const perms = computed(() =>
    formPermissions(dt.value, document.value as Record<string, unknown> | null, !id, auth.user?.roles ?? []),
  )

  // Fields read-only for this user's roles: shown, but kept (the server refuses a change).
  // Plus `set_only_once` fields once saved with a value - the server refuses those too.
  const readonlyFields = computed(() => {
    const saved = document.value as Record<string, unknown> | null
    const byRole = formReadonlyFields(dt.value, saved, !id, auth.user?.roles ?? [])
    if (!id || !saved) return byRole
    const setOnce = (dt.value?.fields ?? [])
      .filter((f) => f.set_only_once && saved[f.fieldname] != null && saved[f.fieldname] !== '')
      .map((f) => f.fieldname)
    return setOnce.length ? [...new Set([...byRole, ...setOnce])] : byRole
  })

  const {
    actions,
    frm,
    displayOverrides,
    reqdOverrides,
    dfPropOverrides,
    sidebarHidden,
    dashboard,
    runEvent: runScriptEvent,
    getLinkFilters,
    setTableSelection,
  } = useClientScripts(doctype, {
    getDoc: () => form.value,
    getFields: () => (dt.value?.fields ?? []) as Record<string, unknown>[],
    getMeta: () => dt.value ?? null,
    isNew: () => !id,
    setValue: (field, value) => {
      form.value[field] = value
    },
    reload,
    save: async () => {
      if (_saveHandler) await _saveHandler()
    },
    markClean,
    lastMessage,
    state: () => ({
      perm: perms.value,
      transitions: transitions.value,
      isDirty: isDirty.value,
      isSaving: isSaving.value,
      isLoading: isLoading.value,
      hasEditableFields: (dt.value?.fields ?? []).some((f) => !LAYOUT_TYPES.has(f.fieldtype) && !f.read_only),
      hasTours: tour.hasTours.value,
    }),
    ui: {
      delete: () => { showDeleteModal.value = true },
      duplicate: () => { void _duplicateHandler?.() },
      discard: () => { router.go(0) },
      rename: () => { showRenameDialog.value = true },
      share: () => { showShareDialog.value = true },
      showLinks: () => { showLinksDialog.value = true },
      showFiles: () => {
        if (!id) return
        void useDialog().component({
          title: i18n.global.t('Files'),
          size: 'large',
          component: () => import('@/components/desk/dialogs/DocFilesDialog.vue'),
          props: { doctype, docId: id },
        })
      },
      toggleActivity: () => { showActivityLog.value = !showActivityLog.value },
      applyTransition: (action) => applyTransition(action),
      startTour: (name) => tour.start(name),
    },
  })

  // on_load of an existing document waits for both its DocType and its data,
  // and runs once - initialize() and the document watcher both ask for it.
  let docOnLoadRan = false
  async function runDocOnLoad(): Promise<boolean> {
    if (!id) return runScriptEvent('on_load')
    if (docOnLoadRan || !dt.value || !document.value) return true
    docOnLoadRan = true
    return runScriptEvent('on_load')
  }

  let _duplicateHandler: (() => void | Promise<void>) | null = null

  // Declarative document actions (DocType.actions bindings)
  useDocActions({
    doctype,
    id,
    dt,
    form: () => form.value,
    actions,
    reload: () => reload(),
  })

  // Keyboard shortcuts declared by actions (`shortcut: 'Ctrl+S'`).
  useActionShortcuts(actions)
  // The command palette (Mod+K) offers them too.
  useActiveForm({ doctype, id, actions })

  // Workflow transitions -> `on_transitions` (global_form.js registers them as actions)
  async function loadTransitions() {
    if (!id || !dt.value?.workflow_state_field) return
    try {
      transitions.value = (await docsApi.getTransitions(doctype, id)) ?? []
    } catch {
      transitions.value = []
    }
    await runScriptEvent('on_transitions')
  }

  // `modified_at` of the document the open transition dialog was filled from.
  let pendingSeenAt: string | undefined
  const seenAt = () => (document.value as Record<string, unknown> | null)?.modified_at as string | undefined

  async function applyTransition(action: string, values?: Record<string, unknown>) {
    const transition = transitions.value.find((t) => t.action === action)
    if (!transition || !id) return
    if (!values && (transition.prompt_fields?.length || transition.require_comment)) {
      transitionError.value = null
      pendingTransition.value = transition
      pendingSeenAt = seenAt()
      return
    }
    transitionBusy.value = true
    try {
      const result = await docsApi.applyTransition(
        doctype, id, action, values,
        // The text on the screen - for a dialog, when it was opened: it keeps
        // those values. An approval of any other text is refused.
        values && pendingTransition.value ? pendingSeenAt : seenAt(),
      )
      pendingTransition.value = null
      // Fields a refused attempt marked are filled now.
      resetValidationErrors()
      await reload()
      // The state stays until everyone needed has approved: only the buttons change.
      const approvals = result?.__approvals as { needed: number; given: number } | undefined
      if (approvals) {
        toast.info(t('Your approval is recorded: {given} of {needed}', approvals))
        await loadTransitions()
      }
    } catch (err: unknown) {
      const { message, fields } = transitionErrors(err)
      // Changed since it was opened: show the current text, to decide again.
      if (isStaleDocument(err)) {
        pendingTransition.value = null
        const load = () => reload().catch(() => { toast.error(t('Load error')) })
        const title = t('The document was changed by someone else')
        // Unsaved edits are the person's to give up.
        if (isDirty.value) {
          toast.warning(message ?? '', title, { duration: Infinity, action: { label: t('Reload'), onClick: () => { void load() } } })
        } else {
          toast.warning(message ?? '', title)
          await load()
        }
        return
      }
      // `required_on_final` fields left empty: shown on the form like a save's errors.
      if (Object.keys(fields).length) {
        validationErrors.value = fields
        focusFirstError()
      }
      if (pendingTransition.value) transitionError.value = message ?? t('Could not apply the transition')
      else toast.error(message ?? t('Could not apply the transition'))
    } finally {
      transitionBusy.value = false
    }
  }

  function isStaleDocument(err: unknown): boolean {
    const response = (err as { response?: { status?: number; data?: { error?: { code?: string } } } })?.response
    return response?.status === 409 && response.data?.error?.code === 'STALE_DOCUMENT'
  }

  /** The refused transition's message, and the `fieldname: message` errors of
   *  a 422 (fields required in the target state) by field. */
  function transitionErrors(err: unknown): { message: string | null; fields: Record<string, string> } {
    const data = (err as { response?: { data?: { detail?: unknown; error?: { message?: unknown; details?: unknown } } } })
      ?.response?.data
    const raw = Array.isArray(data?.error?.details) ? data.error.details : data?.detail
    if (!Array.isArray(raw)) {
      const text = typeof raw === 'string' ? raw : data?.error?.message
      return { message: typeof text === 'string' && text.trim() ? text : null, fields: {} }
    }
    const fields: Record<string, string> = {}
    const messages: string[] = []
    for (const item of raw) {
      if (typeof item !== 'string' || !item.trim()) continue
      const match = item.match(/^([a-zA-Z0-9_]+):\s*(.+)$/)
      if (match) fields[match[1]] ??= match[2]
      messages.push(match ? match[2] : item)
    }
    return { message: messages.length ? messages.join('; ') : null, fields }
  }

  // The allowed transitions depend on the state - reload them with the document.
  watch(
    () => [(document.value as Record<string, unknown> | null)?.modified_at, dt.value?.workflow_state_field],
    () => { void loadTransitions() },
  )

  // Validation
  const { validationErrors, resetValidationErrors, revealField, focusFirstError, validateForm } = useFormValidation({
    doctype,
    dt,
    form,
    displayOverrides,
    reqdOverrides,
    toast,
    activeTab,
    saved: computed(() => document.value as Record<string, unknown> | null),
  })

  // Link creation (quick entry + full navigation)
  const { startLinkCreate, finishLinkCreate, restoreLinkDraft } = useLinkCreate()

  const showDeleteModal = ref(false)

  const {
    quickEntryDt,
    quickEntryPreset,
    isQuickEntryOpen,
    handleCreateNew,
    onQuickEntrySaved,
    closeQuickEntry,
  } = useFormLinkCreation({
    doctype,
    id,
    workspace,
    form,
    markAllowLeave: () => markAllowLeave(),
    loadDocType: (name: string) => dtStore.get(name),
    startLinkCreate: ({ linkedDoctype, preset, fieldname, parentDoctype, parentId, formSnapshot, workspace: ws }) => {
      startLinkCreate(linkedDoctype, preset, fieldname, parentDoctype, parentId, formSnapshot, ws)
    },
    navigateToNew: (linkedDoctype, preset) => {
      // Scalars ride the URL; rows of a table (a child-table link's preset) go
      // through history state - they do not survive String().
      const query: Record<string, string> = {}
      const rows: Record<string, unknown> = {}
      for (const [k, v] of Object.entries(preset)) {
        if (v !== null && typeof v === 'object') rows[k] = v
        else query[k] = String(v)
      }
      const state = Object.keys(rows).length ? { initial_data: JSON.stringify(rows) } : undefined
      void router.push({ path: docUrl(linkedDoctype, 'new', workspace), query, state })
    },
  })

  // Navigation guard (dirty leave warning + Escape shortcut)
  const { showLeaveModal, markAllowLeave, confirmLeave, cancelLeave, goToList } = useFormNavigation({
    router,
    doctype,
    workspace,
    isDirty,
    showDeleteModal,
    isQuickEntryOpen,
  })

  // WebSocket doc-change watcher
  const { timelineRefreshKey } = useFormDocWatcher({
    onEvent: docWs.onEvent,
    isDirty,
    doctype,
    id,
    queryClient,
    toast,
    document,
    userId: () => auth.user?.id,
  })

  // Save
  const { handleSave } = useFormSave({
    doctype,
    id,
    workspace,
    dt,
    userId: auth.user?.id,
    form,
    validationErrors,
    save,
    reload: reloadStored,
    runScriptEvent,
    validateForm,
    focusFirstError,
    markAllowLeave,
    finishLinkCreate,
    queryClient,
    dtStore,
    router,
    toast,
  })
  _saveHandler = handleSave

  // Initialization (defaults, URL params, duplicate, on_load)
  const { initialize } = useFormInitialization({
    doctype,
    id,
    dt,
    userId: auth.user?.id,
    form,
    loadDocType: async (name: string) => {
      if (name === doctype) dtStore.invalidate(name)
      return dtStore.get(name)
    },
    restoreLinkDraft,
    info: (message: string) => toast.info(message),
    runOnLoad: () => runDocOnLoad(),
    checkForDraft,
  })

  // Delete / Duplicate / Version restore
  const { onVersionRestored, handleDelete, handleDuplicate } = useFormActions({
    doctype,
    id,
    workspace,
    getCopy: docsApi.getCopy,
    showDeleteModal,
    remove,
    goToList,
    markAllowLeave,
    router,
    queryClient,
    toast,
  })
  _duplicateHandler = handleDuplicate

  // Title + reactive form update (triggers on_change scripts)
  const { docTitle, onFormUpdate } = useFormDocumentView({
    id,
    dt,
    document: computed(() => (document.value as Record<string, unknown> | null)),
    form,
    runOnChange: (change) => {
      void runScriptEvent('on_change', change)
    },
  })


  // fetch_from field population
  useFetchFrom({
    doctype: dt,
    modelValue: form,
    updateField: (fieldname, value) => {
      form.value[fieldname] = value
    },
  })

  // Provide link-filter resolver to all descendant Link fields
  provide('getLinkFilters', getLinkFilters)
  provide('docContext', { doctype, getId: () => id })

  // Lifecycle
  onMounted(async () => {
    await initialize()
  })

  // An existing document runs on_load once, when its data is there: before
  // the fetch frm.doc is empty, and a second run (cached doc, then a refetch)
  // let the first run's async dashboard calls land after the reset - twice.
  // A document already in the query cache counts as there: otherwise the form
  // mounted again offers no draft (and no `loaded`) until the data changes.
  // `loaded` also waits for the DocType: the title comes from its title_field.
  if (id) {
    onceLoaded(document, () => checkForDraft())
    onceLoaded(computed(() => (dt.value ? document.value : null)), async () => {
      emits.onLoaded?.({ doctype, id, title: docTitle.value })
      await runDocOnLoad()
    })

    const unwatchErr = watch(isError, (failed) => {
      if (failed) {
        unwatchErr()
        emits.onNotFound?.({ doctype, id })
      }
    })
  }

  // Public surface
  // Fields only some roles may change, this user among them: their own `read_only` lifts.
  const editableFields = computed(() =>
    formEditableFields(dt.value, id ? (document.value as Record<string, unknown> | null) : null, auth.user?.roles ?? []),
  )

  // Client-script df overrides, with permission read-only fields on top.
  const fieldPropOverrides = computed(() => {
    const merged: Record<string, Record<string, unknown>> = { ...dfPropOverrides }
    // A client script's own read_only stays.
    for (const f of editableFields.value) merged[f] = { read_only: false, ...merged[f] }
    for (const f of readonlyFields.value) merged[f] = { ...merged[f], read_only: true }
    return merged
  })

  return {
    // State
    dt,
    form,
    document,
    docTitle,
    activeTab,
    isLoading,
    activeTour: tour.active,
    finishTour: tour.finish,
    revealField,
    isError,
    isDirty,
    isSaving,
    perms,

    // Unsaved-changes draft
    pendingDraft,
    restoreDraft,
    discardDraft,

    // Validation
    validationErrors,

    // Client scripts (+ declarative DocType.actions bindings, prepended)
    // Buttons & menu items (core/actions.ts) and the dialogs they open
    actions,
    frm,
    reload,
    showRenameDialog,
    showShareDialog,
    showLinksDialog,
    showActivityLog,
    transitions,
    pendingTransition,
    transitionError,
    transitionBusy,
    applyTransition,
    displayOverrides,
    reqdOverrides,
    dfPropOverrides: fieldPropOverrides,
    sidebarHidden,
    dashboard,

    // Presence / Real-time
    presenceUsers,
    timelineRefreshKey,
    fieldLocks,
    focusField,
    blurField,

    // Modals
    showDeleteModal,
    showLeaveModal,

    // Quick entry
    quickEntryDt,
    quickEntryPreset,
    isQuickEntryOpen,

    // Actions
    handleSave,
    handleDelete,
    handleDuplicate,
    onVersionRestored,
    onFormUpdate,
    handleCreateNew,
    onQuickEntrySaved,
    closeQuickEntry,
    confirmLeave,
    cancelLeave,
    goToList,
    rename,
    setTableSelection,
  }
}
