import { ref, computed, watch } from 'vue'
import { defineStore } from 'pinia'
import type { DocType, DocField, FieldType } from '@/types'
import { parseLayout } from '@/core/composables/useFormLayout'
import type { FormLayout } from '@/core/composables/useFormLayout'
import { useBuilderLayout, newDesignerField } from '@/core/composables/builder/useBuilderLayout'
import { computeIndexHints } from '@/core/indexHints'
import { pruneConstraints, renameConstraints } from '@/core/constraints'
import type { IndexHint } from '@/types'

/**
 * Designer-only state for the DocType "Конструктор" tab.
 *
 * The document itself (load / save / dirty tracking) is owned by
 * `useFormController` on the surrounding standard form - this store only holds
 * the working copy the canvas mutates and the current field selection, keyed by
 * fieldname so it survives reorders and splices. `DesignerTab.vue` seeds
 * `doctype` on mount and mirrors every change back out via `update:modelValue`.
 */
export const useBuilderStore = defineStore('builder', () => {
  const doctype = ref<DocType | null>(null)
  const selectedFieldName = ref<string | null>(null)

  // Selection

  function selectField(fieldname: string | null) {
    if (fieldname === null || !doctype.value) {
      selectedFieldName.value = null
      return
    }
    selectedFieldName.value =
      doctype.value.fields.some((f) => f.fieldname === fieldname) ? fieldname : null
  }

  // Drop a selection whose field was removed by a structural edit.
  watch(
    () => doctype.value?.fields,
    (fields) => {
      if (
        selectedFieldName.value &&
        !(fields ?? []).some((f) => f.fieldname === selectedFieldName.value)
      ) {
        selectedFieldName.value = null
      }
    },
  )

  // Computed

  const selectedField = computed<DocField | null>(() => {
    if (!selectedFieldName.value || !doctype.value) return null
    return doctype.value.fields.find((f) => f.fieldname === selectedFieldName.value) ?? null
  })

  const layout = computed<FormLayout>(() => {
    const fields = doctype.value?.fields
    if (!Array.isArray(fields)) return []
    return parseLayout(fields)
  })

  const indexHints = computed<IndexHint[]>(() => computeIndexHints(doctype.value))

  const {
    generateFieldname,
    rebuildFlatFields,
    addTab,
    removeTab: removeTabLayout,
    addSection,
    promoteImplicitSection,
    removeSection: removeSectionLayout,
    setSectionColumns,
    setColumnWidth,
    addFieldToColumn,
  } = useBuilderLayout({ doctype, selectField })

  // A removed field leaves the composite constraints that named it - the saved
  // definition would otherwise fail validation.
  function keepConstraints(remove: () => void) {
    const before = new Set(doctype.value?.fields.map((f) => f.fieldname) ?? [])
    remove()
    if (!doctype.value) return
    const patch = pruneConstraints(doctype.value, before)
    if (Object.keys(patch).length) doctype.value = { ...doctype.value, ...patch }
  }

  function removeTab(tabFieldname: string) {
    keepConstraints(() => removeTabLayout(tabFieldname))
  }

  function removeSection(sectionFieldname: string) {
    keepConstraints(() => removeSectionLayout(sectionFieldname))
  }

  // Field CRUD (by fieldname)

  // A fieldname is typed letter by letter and may pass through another field's
  // name. The rename in progress: which field, its first name, and the
  // constraints as they were then - each letter renames in those.
  type Constraints = Pick<DocType, 'unique_together' | 'indexes'>
  interface Rename { index: number; count: number; from: string; now: string; before: Constraints; after: string }
  let rename: Rename | null = null

  const constraintsOf = (dt: DocType): Constraints => ({ unique_together: dt.unique_together, indexes: dt.indexes })

  /** The rename going on for *fieldname* - unless the fields or the constraints
   *  were changed otherwise since. */
  function currentRename(dt: DocType, fieldname: string): Rename | null {
    return rename &&
      rename.now === fieldname &&
      rename.count === dt.fields.length &&
      dt.fields[rename.index]?.fieldname === fieldname &&
      rename.after === JSON.stringify(constraintsOf(dt))
      ? rename
      : null
  }

  function updateField(fieldname: string, patch: Partial<DocField>) {
    if (!doctype.value) return
    const current = currentRename(doctype.value, fieldname)
    const idx = current?.index ?? doctype.value.fields.findIndex((f) => f.fieldname === fieldname)
    if (idx === -1) return

    const next: DocType = {
      ...doctype.value,
      fields: doctype.value.fields.map((f, i) => (i === idx ? { ...f, ...patch } : f)),
    }
    // A renamed field stays in the composite constraints that name it. While
    // another field holds the new name, they keep the first one.
    const to = patch.fieldname
    if (to !== undefined && to !== fieldname) {
      const from = current?.from ?? fieldname
      const before = current?.before ?? constraintsOf(doctype.value)
      const taken = (name: string) => next.fields.some((f, i) => i !== idx && f.fieldname === name)
      Object.assign(next, before)
      if (to && !taken(to) && !taken(from)) Object.assign(next, renameConstraints(next, from, to))
      rename = { index: idx, count: next.fields.length, from, now: to, before, after: JSON.stringify(constraintsOf(next)) }
    }
    doctype.value = next

    // Keep the selection pinned to a field that was just renamed.
    if (patch.fieldname && patch.fieldname !== fieldname && selectedFieldName.value === fieldname) {
      selectedFieldName.value = patch.fieldname
    }
  }

  function removeField(fieldname: string) {
    if (!doctype.value) return
    if (!doctype.value.fields.some((f) => f.fieldname === fieldname)) return

    keepConstraints(() => {
      doctype.value = {
        ...doctype.value!,
        fields: doctype.value!.fields.filter((f) => f.fieldname !== fieldname),
      }
    })
    // Orphaned selection is cleared by the watcher above.
  }

  function updateDocType(patch: Partial<DocType>) {
    if (!doctype.value) return
    doctype.value = { ...doctype.value, ...patch }
  }

  // Simple add (for palette click)

  function addField(fieldtype: FieldType) {
    if (!doctype.value) return
    const newField = newDesignerField(generateFieldname(fieldtype), fieldtype)
    doctype.value = {
      ...doctype.value,
      fields: [...doctype.value.fields, newField],
    }
    selectField(newField.fieldname)
  }

  return {
    doctype,
    selectedFieldName,
    selectedField,
    layout,
    indexHints,
    addField,
    removeField,
    updateField,
    updateDocType,
    selectField,
    generateFieldname,
    rebuildFlatFields,
    addTab,
    removeTab,
    addSection,
    promoteImplicitSection,
    removeSection,
    setSectionColumns,
    setColumnWidth,
    addFieldToColumn,
  }
})
