import { computed } from 'vue'
import type { DocField } from '@/types'
import { getNonPhysicalTypeSet } from '@/core/fieldRegistry'
import i18n from '@/plugins/i18n'
import { useViewSetting } from '@/core/composables/useViewSetting'

export interface ListColumn {
  key: string
  label: string
  sortable: boolean
}

const STRUCTURAL = getNonPhysicalTypeSet()

/**
 * Audit columns every DocType table has. Offered in the column picker after the
 * DocType's own fields; the API labels owner / modified_by like a Link to User.
 */
export function systemListFields(): DocField[] {
  const t = i18n.global.t
  const sys = (fieldname: string, label: string, fieldtype: DocField['fieldtype'], options?: string): DocField =>
    ({ fieldname, label, fieldtype, options, required: false, read_only: true })
  return [
    sys('owner', t('Created by'), 'Link', 'User'),
    sys('modified_by', t('Last updated by'), 'Link', 'User'),
    sys('created_at', t('Created on'), 'Datetime'),
    sys('modified_at', t('Last updated'), 'Datetime'),
  ]
}

/**
 * "Created by" / "Last updated by" as filter fields: a person is picked (a Link
 * to User), not an email typed (#357). Skips any the DocType defines itself.
 */
export function userFilterFields(own: DocField[]): DocField[] {
  const names = new Set(own.map((f) => f.fieldname))
  return systemListFields()
    .filter((f) => f.options === 'User' && !names.has(f.fieldname))
    .map((f) => ({ ...f, in_filter: true }))
}

export function useListColumns(
  doctype: string,
  fields: () => DocField[],
  titleField?: () => string | undefined,
  /** The DocType's own default columns ("Save as default for all"), in order. */
  listColumns?: () => string[] | null | undefined,
) {
  // The user's columns, on the server (localStorage caches them) - null: the defaults.
  const _savedKeys = useViewSetting<string[]>(doctype, 'columns', `grunt_columns_v2_${doctype}`, {
    valid: (v): v is string[] => Array.isArray(v) && v.every((k) => typeof k === 'string'),
  })

  // All non-structural fields that can be shown as columns
  const allAvailableColumns = computed<ListColumn[]>(() =>
    fields()
      .filter(f => !STRUCTURAL.has(f.fieldtype) && !f.hidden && !f.report_hide)
      .map(f => ({ key: f.fieldname, label: f.label, sortable: true }))
  )

  // Default visible = the DocType's list_columns, else the in_list_view fields
  const defaultKeys = computed<string[]>(() => {
    const own = listColumns?.()
    if (own?.length) return own
    let cols = fields().filter(f => f.in_list_view && !f.hidden).map(f => f.fieldname)
    if (!cols.length) cols = ['name']

    const tf = titleField?.()
    if (tf && cols.includes(tf)) {
      // Move title field to front
      cols = [tf, ...cols.filter(c => c !== tf)]
    }

    return cols
  })

  // Currently visible keys (saved or default)
  const visibleKeys = computed<string[]>(() => _savedKeys.value ?? defaultKeys.value)

  // Visible columns in order
  const visibleColumns = computed<ListColumn[]>(() =>
    visibleKeys.value
      .map(key => allAvailableColumns.value.find(c => c.key === key))
      .filter((c): c is ListColumn => c !== undefined)
  )

  function isVisible(key: string): boolean {
    return visibleKeys.value.includes(key)
  }

  function toggleCol(key: string) {
    const current = visibleKeys.value
    const next = current.includes(key)
      ? current.filter(k => k !== key)
      : [...current, key]
    _savedKeys.value = next
  }

  function reorderCols(oldIndex: number, newIndex: number) {
    const current = [...visibleKeys.value]
    const [moved] = current.splice(oldIndex, 1)
    current.splice(newIndex, 0, moved)
    _savedKeys.value = current
  }

  function setVisibleKeys(keys: string[]) {
    _savedKeys.value = keys
  }

  // Back to in_list_view defaults
  function resetCols() {
    _savedKeys.value = null
  }

  // True when the user has saved a custom selection (differs from defaults)
  const isCustomized = computed(() => _savedKeys.value !== null)

  return { allAvailableColumns, visibleColumns, visibleKeys, defaultKeys, isVisible, toggleCol, reorderCols, setVisibleKeys, resetCols, isCustomized }
}
