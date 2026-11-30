/**
 * The shape of an app's file source - see core/fileSources.ts. Kept apart
 * from the registry: the registry imports the apps' source modules, and they
 * import this.
 */
import type { Component } from 'vue'

/** What the host asks for - the source tailors what it makes. */
export interface FileSourceContext {
  /** An image field: images only (a scanner makes JPEG/PNG, not PDF). */
  imageOnly: boolean
  /** The host takes several files (a single field takes the first). */
  multiple: boolean
  /** The document the files go to, when there is one. */
  doctype?: string
  /** Empty - not saved yet. */
  docId?: string | null
}

/** Props of a source's component. */
export type FileSourceProps = FileSourceContext

export interface FileSourceDefinition {
  /** Message id of the menu item and the dialog title. */
  label: string
  icon?: Component
  /** Sorts the app sources among themselves (default 50); they come after the core's. */
  order?: number
  /** Offer it here? (no scanner on a phone, images only...). Default - always. */
  available?: (ctx: FileSourceContext) => boolean
  /** A wider dialog (previews, settings). */
  wide?: boolean
  /** The dialog's body; emits `files: [File[]]` or `cancel`. Loaded on first use. */
  component: () => Promise<Component | { default: Component }>
}

export interface FileSource extends FileSourceDefinition {
  /** "<app>/<name>". */
  id: string
  app: string
}

export function defineFileSource(def: FileSourceDefinition): FileSourceDefinition {
  return def
}

