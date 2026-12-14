import { describe, expect, it } from 'vitest'
import { fieldSelectOptions, parseSelectOptions, selectOptionLabel } from '@/lib/selectOptions'

describe('selectOptions', () => {
  it('keeps values and falls back to the value as label', () => {
    expect(parseSelectOptions('Open\nlist|LayoutList')).toEqual([
      { value: 'Open', label: 'Open', icon: null },
      { value: 'list', label: 'list', icon: 'LayoutList' },
    ])
  })

  it('uses translated captions without touching values', () => {
    const opts = parseSelectOptions('Open\nClosed', { Open: 'Відкрито' })
    expect(opts.map((o) => [o.value, o.label])).toEqual([['Open', 'Відкрито'], ['Closed', 'Closed']])
  })

  it('selectOptionLabel resolves one stored value', () => {
    expect(selectOptionLabel({ option_labels: { High: 'Високий' } }, 'High')).toBe('Високий')
    expect(selectOptionLabel({}, 'Low')).toBe('Low')
    expect(selectOptionLabel(undefined, null)).toBe('')
  })

  it('sorts by caption only with sort_options', () => {
    const field = { options: 'Lviv\nKyiv\nyalta\nІрпінь', option_labels: { Kyiv: 'Київ', Lviv: 'Львів' } }
    expect(fieldSelectOptions(field).map((o) => o.value)).toEqual(['Lviv', 'Kyiv', 'yalta', 'Ірпінь'])
    expect(fieldSelectOptions({ ...field, sort_options: true }, 'uk').map((o) => o.label))
      .toEqual(['Ірпінь', 'Київ', 'Львів', 'yalta'])
  })
})
