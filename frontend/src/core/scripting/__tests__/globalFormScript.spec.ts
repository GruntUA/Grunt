import { beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const script = readFileSync(resolve(__dirname, '../../../../../grunt/metadata/doctypes/DocType/global_form.js'), 'utf8')

vi.mock('@/core/api/client', () => ({
  default: { request: () => ({ data: { data: [{ name: 'grunt:global_form.js', script }] } }) },
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ user: { id: 'a@x', email: 'a@x' } }) }))

import { clearScriptCache, createGruntProxy, executeClientScripts, type FormProxy } from '../executor'

async function load(meta: Record<string, unknown>, doc: Record<string, unknown> = {}) {
  const set_df_property = vi.fn()
  const frm = { meta, perm: {}, doc, actions: { add: vi.fn() }, set_df_property } as unknown as FormProxy
  await executeClientScripts('Paper', 'on_load', frm, createGruntProxy({}))
  return set_df_property
}

describe('global_form.js: the official number', () => {
  beforeEach(() => clearScriptCache())

  it('says which status gives it', async () => {
    const set = await load({ number_field: 'no', number_on_state: 'Signed' })
    expect(set).toHaveBeenCalledWith('no', 'description', 'Assigned when the status becomes “Signed”')
  })

  it('says it comes on save without a status', async () => {
    const set = await load({ number_field: 'no' })
    expect(set).toHaveBeenCalledWith('no', 'description', 'Assigned on save')
  })

  it('keeps the description of the field and stops once there is a number', async () => {
    const fields = [{ fieldname: 'no', description: 'Official' }]
    const set = await load({ number_field: 'no', fields })
    expect(set).toHaveBeenCalledWith('no', 'description', 'Official\nAssigned on save')
    expect(await load({ number_field: 'no', fields }, { no: '001' })).not.toHaveBeenCalled()
  })

  it('leaves other DocTypes alone', async () => {
    expect(await load({})).not.toHaveBeenCalled()
  })
})

describe('global_form.js: the approval sheet', () => {
  beforeEach(() => clearScriptCache())

  it('is offered only where the workflow collects approvals', async () => {
    const add = vi.fn()
    const print = vi.fn()
    const base = { perm: { print: true }, doc: {}, actions: { add }, set_df_property: vi.fn(), print }
    const frm = { ...base, meta: { workflow_approvals: true } } as unknown as FormProxy
    await executeClientScripts('Paper', 'on_load', frm, createGruntProxy({}))
    const sheet = add.mock.calls.map(([a]) => a).find((a) => a.id === 'approval_sheet')
    expect(sheet.visible(frm)).toBe(true)
    expect(sheet.visible({ ...frm, meta: {} })).toBe(false)
    sheet.action(frm)
    expect(print).toHaveBeenCalledWith('html', { print_format: 'approval_sheet' })
  })
})
