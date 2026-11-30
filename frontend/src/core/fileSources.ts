/**
 * Ways to add a file that apps ship - next to the core's own (the computer,
 * the camera, a link, the user's files): bench/apps/<app>/file_sources/<name>.ts,
 * a default export made with `defineFileSource`:
 *
 *   // apps/scan/file_sources/scanner.ts
 *   import { defineFileSource } from '@/core/defineFileSource'
 *   import { ScanLine } from '@lucide/vue'
 *
 *   export default defineFileSource({
 *     label: 'From the scanner',
 *     icon: ScanLine,
 *     available: () => !/Android|iPhone|iPad/.test(navigator.userAgent),
 *     component: () => import('../desk/ScanDialog.vue'),
 *   })
 *
 * The source appears in every «add a file» menu: quick upload of a field or
 * the rich-text editor, the form's «Files», the «Create» menu of the file
 * explorer (and so the attach picker). Choosing it opens `component` in a
 * dialog titled with the label; the component gets `FileSourceProps` and
 * emits `files` with what it produced (`File[]`) - or `cancel`. The host
 * uploads the files the way it uploads any other: same folder, same
 * document, same checks - the source only makes them.
 *
 * Only `<name>.ts` files right in file_sources/ are sources; keep their
 * helpers elsewhere in the app. The label is a message id, translated with the
 * app's translations.
 */
import { markRaw } from 'vue'
import type { FileSource, FileSourceContext, FileSourceDefinition } from './defineFileSource'

export type { FileSource, FileSourceContext, FileSourceProps } from './defineFileSource'

const sources: FileSource[] = []

/** Adds sources from a glob result keyed by `.../<app>/file_sources/<name>.ts`. */
export function registerFileSources(modules: Record<string, unknown>): void {
  for (const [path, mod] of Object.entries(modules)) {
    const m = path.match(/([^/]+)\/file_sources\/([^/]+)\.ts$/)
    const def = (mod as { default?: FileSourceDefinition } | undefined)?.default
    if (!m || !def || typeof def.label !== 'string' || typeof def.component !== 'function') {
      console.warn(`[fileSources] Not a file source: ${path}`)
      continue
    }
    const id = `${m[1]}/${m[2]}`
    if (sources.some((s) => s.id === id)) continue
    sources.push({ ...def, icon: def.icon && markRaw(def.icon), id, app: m[1]! })
  }
  sources.sort((a, b) => (a.order ?? 50) - (b.order ?? 50) || a.id.localeCompare(b.id))
}

registerFileSources(import.meta.glob('@apps/*/file_sources/*.ts', { eager: true }))

/**
 * The app sources to offer for this host, in order. *installed* - the apps of
 * this site (the user's `apps` from the server): the bundle holds every app of
 * the bench, also ones this site doesn't have. Unknown (`undefined`) - no
 * filter by app.
 */
export function fileSources(ctx: FileSourceContext, installed?: readonly string[] | null): FileSource[] {
  return sources.filter((s) => {
    if (installed && !installed.includes(s.app)) return false
    try {
      return s.available ? s.available(ctx) : true
    } catch (e) {
      console.error(`[fileSources] ${s.id}: available() failed`, e)
      return false
    }
  })
}

/** Forget every source - tests only. */
export function _resetFileSources(): void {
  sources.length = 0
}
