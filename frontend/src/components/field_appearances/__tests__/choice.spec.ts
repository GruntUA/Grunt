import { afterEach, describe, expect, it } from 'vitest'
import { flushPromises, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'
import Radio from '../radio/Field.vue'
import Buttons from '../buttons/Field.vue'
import SwitchField from '../switch/Field.vue'
import YesNo from '../yes_no/Field.vue'
import { STATUS_CONFIG, statusToneClass } from '@/core/status'
import { getAppearancesFor } from '@/core/fieldAppearances'
import { docField, mountField } from './mountField'

let w: VueWrapper | undefined
afterEach(() => { w?.unmount(); document.body.innerHTML = '' })

const select = (extra = {}) =>
  docField('Select', { options: 'new|Star\ndone', option_labels: { new: 'New one', done: 'Done' }, ...extra })
const chosen = () => w!.findAll('[data-option]').filter((o) => o.attributes('data-chosen') === 'true').map((o) => o.text())
/** The control of the option with this caption. */
const option = (caption: string) => w!.findAll('[data-option]').find((o) => o.text() === caption)!
const control = (caption: string) => {
  const o = option(caption)
  return o.element.tagName === 'BUTTON' ? o : o.find('button')
}

it('are found for their types', () => {
  expect(getAppearancesFor('Select').map((a) => a.name)).toEqual(expect.arrayContaining(['radio', 'buttons']))
  expect(getAppearancesFor('Check').map((a) => a.name)).toEqual(expect.arrayContaining(['switch', 'yes_no']))
})

describe.each([['radio', Radio], ['buttons', Buttons]])('Select as %s', (name, cmp) => {
  function render(field = select(), value: unknown = null, options = {}) {
    const mounted = mountField(cmp, field, value, options)
    w = mounted.w
    return mounted
  }

  it('shows the captions, stores the values, says nothing on mount', async () => {
    const { emitted } = render()
    await flushPromises()
    expect(w!.findAll('[data-option]').map((o) => o.text())).toEqual(['New one', 'Done'])
    expect(emitted()).toEqual([])
    await control('New one').trigger('click')
    expect(emitted()).toEqual(['new'])
    expect(chosen()).toEqual(['New one'])
  })

  it('keeps a stored value that is no longer an option', async () => {
    const { emitted } = render(select(), 'archived')
    await flushPromises()
    expect(chosen()).toEqual(['archived'])
    expect(emitted()).toEqual([])
  })

  it.each([{ props: { disabled: true }, field: {} }, { props: {}, field: { read_only: true } }])('is locked: %o', async ({ props, field }) => {
    const { emitted } = render(select(field), 'new', props)
    await control('Done').trigger('click')
    expect(emitted()).toEqual([])
    expect(w!.find('[aria-label="Clear"]').exists()).toBe(false)
  })

  it('has the colours of the status field', () => {
    const indicators = [{ value: 'done', label: 'Finished', color: 'success' }]
    render(select({ fieldname: 'status' }), 'done', { provide: { [STATUS_CONFIG as symbol]: ref({ field: 'status', indicators }) } })
    expect(chosen()).toEqual(['Finished'])
    expect(w!.html()).toContain(statusToneClass('success').split(' ')[0])
  })

  it('clears an optional field, not a required one', async () => {
    const clear = async () => {
      if (name === 'buttons') await control('New one').trigger('click')
      else await w!.find('[aria-label="Clear"]').trigger('click')
    }
    const { emitted } = render(select(), 'new')
    await clear()
    expect(emitted()).toEqual([null])
    expect(chosen()).toEqual([])
    w!.unmount()

    const required = render(select({ required: true }), 'new')
    if (name === 'buttons') await clear()
    else expect(w!.find('[aria-label="Clear"]').exists()).toBe(false)
    expect(required.emitted()).toEqual([])
    expect(chosen()).toEqual(['New one'])
  })
})

describe('Check', () => {
  it('as a switch', async () => {
    const mounted = mountField(SwitchField, docField('Check', { label: 'Agreed' }), null)
    w = mounted.w
    const toggle = w.find('[role="switch"]')
    expect(toggle.attributes('aria-checked')).toBe('false')
    expect(w.find('label').text()).toContain('Agreed')
    expect(mounted.emitted()).toEqual([])
    await toggle.trigger('click')
    expect(mounted.emitted()).toEqual([true])
  })

  it('as Yes / No', async () => {
    const mounted = mountField(YesNo, docField('Check'), null)
    w = mounted.w
    await flushPromises()
    expect(chosen()).toEqual(['No'])
    expect(mounted.emitted()).toEqual([])
    await control('Yes').trigger('click')
    await control('No').trigger('click')
    expect(mounted.emitted()).toEqual([true, false])
  })
})
