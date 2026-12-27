import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import i18n from '@/plugins/i18n'
import type { DocType } from '@/types'
import ConstraintsPanel from '../ConstraintsPanel.vue'

function doctype(extra: Partial<DocType> = {}): DocType {
  return {
    name: 'Allocation',
    label: 'Allocation',
    module: 'hr',
    fields: [
      { fieldname: 'employee', label: 'Employee', fieldtype: 'Data' },
      { fieldname: 'year', label: 'Year', fieldtype: 'Int' },
      { fieldname: 'code', label: 'Code', fieldtype: 'Data', unique: true },
    ],
    ...extra,
  }
}

const mountPanel = (dt: DocType) => mount(ConstraintsPanel, { props: { doctype: dt }, global: { plugins: [i18n] } })
const button = (w: ReturnType<typeof mountPanel>, text: string) =>
  w.findAll('button').find((b) => b.text().trim().endsWith(text))!

describe('ConstraintsPanel', () => {
  it('adds a unique_together entry of the fields picked', async () => {
    const w = mountPanel(doctype())
    await w.findAll('section')[0].find('button').trigger('click') // Add
    await button(w, 'Year').trigger('click')
    await button(w, 'Employee').trigger('click')
    const confirm = w.findAll('section')[0].findAll('button').at(-1)!
    await confirm.trigger('click')
    expect(w.emitted('update')).toEqual([[{ unique_together: [['year', 'employee']] }]])
  })

  it('refuses an index entry that exists - same fields in the same order', async () => {
    const w = mountPanel(doctype({ indexes: [['employee', 'year']] }))
    await w.findAll('section')[1].find('button').trigger('click')
    await button(w, 'Employee').trigger('click')
    await button(w, 'Year').trigger('click')
    expect(w.findAll('section')[1].findAll('button').at(-1)!.attributes('disabled')).toBeDefined()
    await button(w, 'Employee').trigger('click')
    await button(w, 'Employee').trigger('click') // now year, employee
    expect(w.findAll('section')[1].findAll('button').at(-1)!.attributes('disabled')).toBeUndefined()
  })

  it('removes an entry and marks a field that is no longer stored', async () => {
    const w = mountPanel(doctype({ unique_together: [['employee', 'gone']] }))
    expect(w.findAll('section')[0].text()).toContain('gone')
    expect(w.find('[data-variant="destructive"], .bg-destructive').exists()).toBe(true)
    await w.findAll('section')[0].find('[aria-label]').trigger('click')
    expect(w.emitted('update')).toEqual([[{ unique_together: [] }]])
  })

  it('opens a single-field Unique in the builder', async () => {
    const w = mountPanel(doctype())
    await w.findAll('section')[2].find('button').trigger('click')
    expect(w.emitted('select-field')).toEqual([['code']])
  })
})
