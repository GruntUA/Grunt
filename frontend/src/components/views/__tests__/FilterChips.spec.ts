import { afterEach, describe, expect, it } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import type { DocField, ListFilter } from '@/types'
import { i18n } from '@/plugins/i18n'
import FilterChips from '../FilterChips.vue'

const FIELDS = [
  { fieldname: 'title', label: 'Title', fieldtype: 'Data', in_filter: true },
  { fieldname: 'qty', label: 'Qty', fieldtype: 'Int' },
] as DocField[]
const title: ListFilter = { fieldname: 'title', label: 'Title', fieldtype: 'Data', op: 'like', value: 'a' }
const qty: ListFilter = { fieldname: 'qty', label: 'Qty', fieldtype: 'Int', op: '>', value: '5' }
const group: ListFilter = { match: 'any', items: [title, qty] }

let w: VueWrapper<InstanceType<typeof FilterChips>> | undefined
afterEach(() => { w?.unmount(); document.body.innerHTML = '' })

function chips(filters: ListFilter[]) {
  w = mount(FilterChips, { props: { filters, fields: FIELDS }, global: { plugins: [i18n] }, attachTo: document.body })
  return w
}
const button = (text: string) => w!.findAll('button').find((b) => b.text() === text)!

describe('FilterChips', () => {
  it('removes just the one crossed out', async () => {
    chips([title, qty])
    await w!.get('[aria-label="Remove filter: Title contains a"]').trigger('click')
    expect(w!.emitted('change')).toEqual([[[qty]]])
  })

  it('edits a condition in place', async () => {
    chips([title, qty])
    await button('Title contains a').trigger('click')
    await flushPromises()
    const input = document.querySelector<HTMLInputElement>('[data-slot="popover-content"] input')!
    expect(input.value).toBe('a')
    input.value = 'b'
    input.dispatchEvent(new Event('input'))
    await flushPromises()
    const apply = [...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === 'Apply')!
    apply.click()
    await flushPromises()
    expect(w!.emitted('change')).toEqual([[[{ ...title, value: 'b', displayValue: undefined }, qty]]])
  })

  it('shows a group as one chip and opens the editor for it', async () => {
    chips([group])
    await button('Title contains a or Qty > 5').trigger('click')
    expect(w!.emitted('edit')).toHaveLength(1)
    expect(w!.emitted('change')).toBeUndefined()
  })

  it('a filter on an unknown field can only be removed', async () => {
    const other: ListFilter = { fieldname: 'gone', label: 'gone', op: '=', value: '1' }
    chips([other])
    expect(button('gone = 1').attributes('disabled')).toBeDefined()
    await w!.get('[aria-label="Remove filter: gone = 1"]').trigger('click')
    expect(w!.emitted('change')).toEqual([[[]]])
  })
})
