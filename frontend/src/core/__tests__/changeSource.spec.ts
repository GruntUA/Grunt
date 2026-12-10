import { describe, expect, it } from 'vitest'
import { actorLabel } from '@/core/changeSource'

// i18n has no catalog loaded in tests - keys come back as English source.
describe('actorLabel', () => {
  it('is the person for a plain edit', () => {
    expect(actorLabel('Ivan Petrenko', 'u1', null)).toBe('Ivan Petrenko')
  })

  it('is the source for a write by the system on its behalf', () => {
    expect(actorLabel('System', 'system', 'idoc')).toBe('idoc')
  })

  it('names both when a person accepted the source\'s suggestion', () => {
    expect(actorLabel('Ivan Petrenko', 'u1', 'idoc')).toBe('Ivan Petrenko, via idoc')
  })
})
