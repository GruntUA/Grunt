import { afterEach, describe, expect, it, vi } from 'vitest'
import { _resetFileSources, fileSources, registerFileSources } from '../fileSources'

const ctx = { imageOnly: false, multiple: true }
const component = async () => ({ template: '<span />' })

afterEach(() => _resetFileSources())

describe('fileSources', () => {
  it('registers <app>/file_sources/<name>.ts as "<app>/<name>", ordered', () => {
    registerFileSources({
      '/bench/apps/scan/file_sources/scanner.ts': { default: { label: 'From the scanner', component } },
      '/bench/apps/esign/file_sources/signed.ts': { default: { label: 'Signed copy', order: 10, component } },
    })
    expect(fileSources(ctx).map((s) => [s.id, s.app])).toEqual([['esign/signed', 'esign'], ['scan/scanner', 'scan']])
  })

  it('offers a source only where available() says so; a failing check hides it', () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => {})
    registerFileSources({
      '/a/scan/file_sources/scanner.ts': { default: { label: 'Scan', component, available: (c: { imageOnly: boolean }) => !c.imageOnly } },
      '/a/x/file_sources/broken.ts': { default: { label: 'Broken', component, available: () => { throw new Error('no') } } },
    })
    expect(fileSources(ctx).map((s) => s.id)).toEqual(['scan/scanner'])
    expect(fileSources({ imageOnly: true, multiple: false })).toEqual([])
    expect(err).toHaveBeenCalled()
  })

  it('skips modules that are not sources and does not register one twice', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const mod = { default: { label: 'Scan', component } }
    registerFileSources({ '/a/scan/file_sources/scanner.ts': mod, '/a/scan/file_sources/util.ts': { helper: 1 } })
    registerFileSources({ '/a/scan/file_sources/scanner.ts': mod })
    expect(fileSources(ctx)).toHaveLength(1)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('util.ts'))
  })

  it("offers only the apps installed on this site; unknown - every app", () => {
    registerFileSources({
      '/a/scan/file_sources/scanner.ts': { default: { label: 'Scan', component } },
      '/a/esign/file_sources/signed.ts': { default: { label: 'Signed', component } },
    })
    expect(fileSources(ctx, ['grunt', 'scan']).map((s) => s.id)).toEqual(['scan/scanner'])
    expect(fileSources(ctx, [])).toEqual([])
    expect(fileSources(ctx, undefined)).toHaveLength(2)
  })
})
