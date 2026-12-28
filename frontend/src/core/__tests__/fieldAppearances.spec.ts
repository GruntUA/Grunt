import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  getAppearancesFor, hasOwnLabel, missingRequirements, registerFrom, resolveAppearance,
  resolveFieldComponent, supportsAppearance,
} from '@/core/fieldAppearances'
import { getAsyncFieldComponent } from '@/core/fieldRegistry'
import { getListCell, resolveListCell } from '@/core/listCellRegistry'
import type { DocField } from '@/types'

const field = (fieldtype: string, extra: Partial<DocField> = {}) =>
  ({ fieldname: 'f', label: 'F', fieldtype, ...extra }) as DocField

/** Registers a folder the way the globs report it. */
function folder(dir: string, manifest: unknown, { vue = true } = {}) {
  registerFrom(
    { [`${dir}/manifest.json`]: { default: manifest } },
    vue ? { [`${dir}/Field.vue`]: async () => ({ default: { template: '<i/>' } }) } : {},
  )
}
const core = (name: string) => `/x/components/field_appearances/${name}`

afterEach(() => vi.restoreAllMocks())

describe('discovery', () => {
  it("names a core appearance by folder, an app's with the app", () => {
    folder(core('dots'), { label: 'Dots', icon: 'dot', types: ['Rating'] })
    folder('/bench/apps/demo/field_appearances/dots', { label: 'Demo dots', icon: 'dot', types: ['Rating'] })
    const names = getAppearancesFor('Rating').map((a) => a.name)
    expect(names).toEqual(expect.arrayContaining(['dots', 'demo/dots']))
    expect(supportsAppearance('dots', 'Rating')).toBe(true)
    expect(supportsAppearance('dots', 'Data')).toBe(false)
  })

  it('skips a broken folder and keeps the rest', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    folder(core('no-types'), { label: 'X', icon: 'x' })
    folder(core('no-vue'), { label: 'X', icon: 'x', types: ['Data'] }, { vue: false })
    folder(core('fine'), { label: 'Fine', icon: 'x', types: ['Data'] })
    expect(warn).toHaveBeenCalledTimes(2)
    expect(getAppearancesFor('Data').map((a) => a.name)).toEqual(['fine'])
  })
})

describe('resolving', () => {
  folder(core('plain'), { label: 'Plain', icon: 'x', types: ['Check', 'Int'] })
  folder(core('compact'), { label: 'Compact', icon: 'x', types: ['Check'], own_label: true, table_inline: true })
  folder(core('ranged'), { label: 'Ranged', icon: 'x', types: ['Int'], requires: ['min_value', 'max_value'] })

  it('falls back to the component of the type, warning once', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const byType = getAsyncFieldComponent('Int')
    expect(resolveFieldComponent(field('Int'))).toBe(byType)
    expect(warn).not.toHaveBeenCalled()
    for (const appearance of ['gone/app', 'compact', 'ranged']) {
      expect(resolveFieldComponent(field('Int', { appearance }))).toBe(byType)
      resolveFieldComponent(field('Int', { appearance }))
    }
    expect(warn).toHaveBeenCalledTimes(3)
  })

  it('counts zero as a set requirement', () => {
    const ranged = getAppearancesFor('Int').find((a) => a.name === 'ranged')!
    expect(missingRequirements(ranged, field('Int', { min_value: 0 }))).toEqual(['max_value'])
    const f = field('Int', { appearance: 'ranged', min_value: 0, max_value: 9 })
    expect(resolveAppearance(f)?.name).toBe('ranged')
  })

  it('gives the same component every time', () => {
    const a = resolveFieldComponent(field('Check', { appearance: 'plain' }))
    expect(a).not.toBe(getAsyncFieldComponent('Check'))
    expect(resolveFieldComponent(field('Int', { appearance: 'plain' }))).toBe(a)
  })

  it('goes into a table cell only when it is compact', () => {
    expect(resolveAppearance(field('Check', { appearance: 'plain' }), 'cell')).toBeNull()
    expect(resolveAppearance(field('Check', { appearance: 'compact' }), 'cell')?.name).toBe('compact')
  })

  it('decides who draws the label', () => {
    expect(hasOwnLabel(field('Check'))).toBe(true)
    expect(hasOwnLabel(field('Check', { appearance: 'plain' }))).toBe(false)
    expect(hasOwnLabel(field('Check', { appearance: 'compact' }))).toBe(true)
    expect(hasOwnLabel(field('Data'))).toBe(false)
  })

  it("uses the type's list cell when it has none", () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    expect(resolveListCell(field('Check', { appearance: 'plain' }))).toBe(getListCell('Check'))
    // A list may get only a part of the field - what the form needs doesn't matter to a cell.
    expect(resolveListCell(field('Int', { fieldname: 'part', appearance: 'ranged' }))).toBe(getListCell('Int'))
    expect(warn).not.toHaveBeenCalled()
  })
})
