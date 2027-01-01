/**
 * Field Appearances
 *
 * The same value drawn another way: a Select as radio buttons, a Rating as
 * smileys. DocField.appearance names one; the field type keeps deciding what
 * is stored, validated and filtered. Without it the type's own <Type>.vue is
 * used - as when the name is unknown (its app is gone) or doesn't fit.
 *
 * Discovered by folder:
 *   components/field_appearances/<name>/     core, named `<name>`
 *   apps/<app>/field_appearances/<name>/     apps, named `<app>/<name>`
 *     manifest.json   label, icon, types + the options of FieldAppearance
 *     Field.vue       the form component (BaseFieldProps, like a type's own)
 *     ListCell.vue    optional list / report cell (see listCellRegistry)
 */

import { defineAsyncComponent, type Component } from 'vue'
import { getAsyncFieldComponent, getFieldDef } from '@/core/fieldRegistry'
import type { DocField } from '@/types'

/** 'cell' - a cell of a child table, where only a compact component fits. */
export type AppearanceContext = 'form' | 'cell'

export interface FieldAppearance {
  /** `radio`, or `<app>/<name>` for an app's */
  name: string
  label: string
  /** Kebab-case Lucide name */
  icon: string
  /** Field types it can draw */
  types: string[]
  /** Field properties it can't work without, e.g. a slider's range */
  requires?: (keyof DocField)[]
  /** It draws the field's label itself. Absent - no, whatever the type does. */
  own_label?: boolean
  /** Compact enough for a table cell */
  table_inline?: boolean
  component: () => Promise<Component>
}

const _registry = new Map<string, FieldAppearance>()
const _components = new Map<string, Component>()

export function registerFieldAppearance(def: FieldAppearance): void {
  _registry.set(def.name, def)
  _components.delete(def.name)
}

/** Appearances that can draw a field type, in registration order. */
export function getAppearancesFor(fieldtype: string): FieldAppearance[] {
  return [..._registry.values()].filter((def) => def.types.includes(fieldtype))
}

export function supportsAppearance(name: string, fieldtype: string): boolean {
  return !!_registry.get(name)?.types.includes(fieldtype)
}

/** Properties the appearance needs and the field doesn't have. */
export function missingRequirements(def: FieldAppearance, field: DocField): (keyof DocField)[] {
  return (def.requires ?? []).filter((key) => field[key] === undefined || field[key] === null || field[key] === '')
}

const _warned = new Set<string>()
function warnOnce(field: DocField, reason: string): null {
  const key = `${field.appearance}|${field.fieldtype}|${field.fieldname}`
  if (!_warned.has(key)) {
    _warned.add(key)
    console.warn(`[FieldAppearances] "${field.appearance}" is not used for ${field.fieldtype} "${field.fieldname}": ${reason}`)
  }
  return null
}

/** The appearance that draws `field` in this place, or null - the type's own component does. */
export function resolveAppearance(field: DocField, context: AppearanceContext = 'form'): FieldAppearance | null {
  if (!field.appearance) return null
  const def = _registry.get(field.appearance)
  if (!def) return warnOnce(field, 'not found')
  if (!def.types.includes(field.fieldtype)) return warnOnce(field, 'it does not support the type')
  const missing = missingRequirements(def, field)
  if (missing.length) return warnOnce(field, `${missing.join(', ')} not set`)
  return context === 'form' || def.table_inline ? def : null
}

/** The component that draws `field`. */
export function resolveFieldComponent(field: DocField, context: AppearanceContext = 'form'): Component {
  const def = resolveAppearance(field, context)
  if (!def) return getAsyncFieldComponent(field.fieldtype)
  let component = _components.get(def.name)
  if (!component) {
    component = defineAsyncComponent(def.component)
    _components.set(def.name, component)
  }
  return component
}

/** True if the field's component draws the label, so the form shouldn't. */
export function hasOwnLabel(field: DocField): boolean {
  const def = resolveAppearance(field)
  return !!(def ?? getFieldDef(field.fieldtype))?.own_label
}

/** Changes that turn `field` into another type - an appearance or a deletion
 * rule (`on_delete`) the new type can't use goes. */
export function typeChangePatch(field: DocField, next: string): Partial<DocField> {
  const drop = !!field.appearance && !supportsAppearance(field.appearance, next)
  const dropRule = !!field.on_delete
    && next !== 'Link' && !(next === 'MultiLink' && field.on_delete !== 'cascade')
  return {
    fieldtype: next,
    ...(drop ? { appearance: null } : {}),
    ...(dropRule ? { on_delete: null } : {}),
  }
}

// Discovery

/** Name of the appearance a file of its folder belongs to. */
export function appearanceName(path: string): string {
  const [root, , name] = path.split('/').slice(-4)
  return root === 'components' ? name : `${root}/${name}`
}

type Manifest = Omit<FieldAppearance, 'name' | 'component'>

function isValidManifest(v: unknown): v is Manifest {
  const m = v as Partial<Manifest> | null
  return typeof m === 'object' && m !== null
    && typeof m.label === 'string'
    && Array.isArray(m.types)
}

/** Registers the folders of `import.meta.glob` results: manifests and the .vue files beside them. */
export function registerFrom(
  manifests: Record<string, unknown>,
  vues: Record<string, (() => Promise<unknown>) | undefined>,
): void {
  for (const [path, module] of Object.entries(manifests)) {
    const manifest = (module as { default?: unknown }).default
    const load = vues[path.replace(/manifest\.json$/, 'Field.vue')]
    if (!isValidManifest(manifest) || !load) {
      console.warn(`[FieldAppearances] ${load ? 'Invalid manifest' : 'No Field.vue'} at ${path}`)
      continue
    }
    registerFieldAppearance({
      ...manifest,
      name: appearanceName(path),
      component: () => load().then((m) => (m as { default: Component }).default),
    })
  }
}

registerFrom(
  import.meta.glob('@/components/field_appearances/*/manifest.json', { eager: true }),
  import.meta.glob('@/components/field_appearances/*/Field.vue'),
)
registerFrom(
  import.meta.glob('@apps/*/field_appearances/*/manifest.json', { eager: true }),
  import.meta.glob('@apps/*/field_appearances/*/Field.vue'),
)
