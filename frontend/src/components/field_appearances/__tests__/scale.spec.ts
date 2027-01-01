import { afterEach, describe, expect, it } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import Numbers from '../numbers/Field.vue'
import NumbersCell from '../numbers/ListCell.vue'
import Smileys from '../smileys/Field.vue'
import Slider from '../slider/Field.vue'
import { faceIndex } from '../smileys/faces'
import { sliderStep } from '../slider/step'
import { resolveListCell } from '@/core/listCellRegistry'
import { docField, mountField } from './mountField'

let w: VueWrapper | undefined
afterEach(() => { w?.unmount(); document.body.innerHTML = '' })

function render(cmp: unknown, field: ReturnType<typeof docField>, value: unknown, options = {}) {
  const mounted = mountField(cmp, field, value, options)
  w = mounted.w
  return mounted
}
const rating = (extra = {}) => docField('Rating', extra)
const pressed = () => w!.findAll('[data-option][data-state="on"]')

describe.each([['numbers', Numbers], ['smileys', Smileys]])('Rating as %s', (_name, cmp) => {
  it('offers every step of the scale and stores a number', async () => {
    const { emitted } = render(cmp, rating({ max_value: 10 }), null)
    const steps = w!.findAll('[data-option]')
    expect(steps).toHaveLength(10)
    expect(steps[6].attributes('aria-label')).toBe('Rate 7')
    await steps[6].trigger('click')
    expect(emitted()).toEqual([7])
    await w!.findAll('[data-option]')[6].trigger('click')
    expect(emitted()).toEqual([7, null])
  })

  it('does not clear a required field', async () => {
    const { emitted } = render(cmp, rating({ required: true }), 4)
    await w!.findAll('[data-option]')[3].trigger('click')
    expect(emitted()).toEqual([])
    expect(pressed()).toHaveLength(1)
  })

  it('shows a value between the steps without touching it', async () => {
    const { emitted } = render(cmp, rating(), 3.5)
    await flushPromises()
    expect(pressed()).toHaveLength(0)
    expect(w!.text()).toContain('3.5')
    expect(emitted()).toEqual([])
  })

  it('is locked when read-only', async () => {
    const { emitted } = render(cmp, rating({ read_only: true }), 2)
    await w!.findAll('[data-option]')[3].trigger('click')
    expect(emitted()).toEqual([])
  })
})

it('numbers have their own list cell', () => {
  const field = rating({ max_value: 10, appearance: 'numbers' })
  expect(resolveListCell(field)).toBe(NumbersCell)
  w = mount(NumbersCell, { props: { value: 7, row: {}, field } })
  expect(w.text()).toBe('7 / 10')
})

it.each([[1, 5, 0], [3, 5, 2], [5, 5, 4], [1, 3, 0], [3, 3, 4], [1, 1, 4]])('face of %i out of %i', (n, max, face) => {
  expect(faceIndex(n, max)).toBe(face)
})

describe('slider', () => {
  const range = (fieldtype: string, min: number, max: number, extra = {}) =>
    docField(fieldtype, { min_value: min, max_value: max, ...extra })
  const thumb = () => w!.find('[role="slider"]')

  it('steps by what the field stores', () => {
    expect(sliderStep(range('Int', 0, 1000))).toBe(1)
    expect(sliderStep(range('Float', 0, 10, { precision: 2 }))).toBe(0.01)
    expect(sliderStep(range('Float', 0, 1))).toBe(0.01)
    expect(sliderStep(range('Percent', 0, 100))).toBe(1)
  })

  it.each([[null, '—'], [150, '150']])('shows %s as is and does not store another value', async (value, text) => {
    const { emitted } = render(Slider, range('Int', 0, 100), value)
    await flushPromises()
    expect(w!.text()).toContain(text)
    expect(emitted()).toEqual([])
  })

  it('moves with the keyboard', async () => {
    const { emitted } = render(Slider, range('Int', 0, 100), 10)
    await flushPromises()
    await thumb().trigger('keydown', { key: 'ArrowRight' })
    expect(emitted()).toEqual([11])
    expect(thumb().attributes('aria-label')).toBe('Field')
    await w!.setProps({ modelValue: 11 })
    expect(thumb().attributes('aria-label')).toBe('Field')
    expect(thumb().attributes('aria-valuetext')).toBe('11')
  })

  it('can choose the minimum of an empty field', async () => {
    const { emitted } = render(Slider, range('Int', 0, 100), null)
    await flushPromises()
    await thumb().trigger('keydown', { key: 'Home' })
    expect(emitted()).toEqual([0])
  })

  it('takes a click on an empty field, not a pointer released over it', async () => {
    const { emitted } = render(Slider, range('Int', 0, 100), null)
    await flushPromises()
    const track = w!.find('[data-slot="slider"]')
    await track.trigger('pointerup')
    expect(emitted()).toEqual([])
    await track.trigger('pointerdown')
    await track.trigger('pointerup')
    expect(emitted()).toEqual([0])
  })

  it('reads an empty field out as empty', async () => {
    render(Slider, range('Percent', 0, 100), null)
    await flushPromises()
    expect(thumb().attributes('aria-valuetext')).toBe('—')
    await w!.setProps({ modelValue: 40 })
    expect(thumb().attributes('aria-valuetext')).toBe('40%')
  })

  it('stores a clean decimal', async () => {
    const { emitted } = render(Slider, range('Float', 0, 1, { precision: 1 }), 0.2)
    await flushPromises()
    await thumb().trigger('keydown', { key: 'ArrowRight' })
    expect(emitted()).toEqual([0.3])
  })

  it('clears an optional field only', async () => {
    const { emitted } = render(Slider, range('Int', 0, 100), 10)
    await w!.find('[aria-label="Clear"]').trigger('click')
    expect(emitted()).toEqual([null])
    w!.unmount()
    render(Slider, range('Int', 0, 100, { required: true }), 10)
    expect(w!.find('[aria-label="Clear"]').exists()).toBe(false)
  })
})
