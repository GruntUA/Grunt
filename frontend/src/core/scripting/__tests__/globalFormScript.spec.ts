import { beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const script = readFileSync(resolve(__dirname, '../../../../../grunt/metadata/doctypes/DocType/global_form.js'), 'utf8')

vi.mock('@/core/api/client', () => ({
  default: { request: () => ({ data: { data: [{ name: 'grunt:global_form.js', script }] } }) },
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ user: { id: 'a@x', email: 'a@x' } }) }))

import { clearScriptCache, createGruntProxy, executeClientScripts, type FormProxy } from '../executor'

async function load(meta: Record<string, unknown>) {
  const set_df_property = vi.fn()
  const frm = { meta, perm: {}, doc: {}, actions: { add: vi.fn() }, set_df_property } as unknown as FormProxy
  await executeClientScripts('Paper', 'on_load', frm, createGruntProxy({}))
  return set_df_property
}

describe('global_form.js: the official number', () => {
  beforeEach(() => clearScriptCache())

  it('says which status gives it', async () => {
    const set = await load({ number_field: 'no', number_on_state: 'Signed' })
    expect(set).toHaveBeenCalledWith('no', 'placeholder', 'Assigned when the status becomes “Signed”')
  })

  it('says it comes on save without a status', async () => {
    const set = await load({ number_field: 'no' })
    expect(set).toHaveBeenCalledWith('no', 'placeholder', 'Assigned on save')
  })

  it('leaves other DocTypes alone', async () => {
    expect(await load({})).not.toHaveBeenCalled()
  })
})
