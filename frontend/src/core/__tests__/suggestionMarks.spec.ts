import { describe, expect, it } from 'vitest'
import { withSuggestionMarks } from '@/core/suggestionMarks'
import type { ChangeSuggestion } from '@/core/api/suggestions'

const row = (over: Partial<ChangeSuggestion>): ChangeSuggestion => ({
  name: 's1', kind: 'Update', fields: ['position'], labels: {}, current_value: {},
  proposed_value: { position: 'Head' }, note: null, source: 'idoc', created_at: '', ...over,
})

// i18n has no catalog loaded in tests - keys come back as English source.
describe('withSuggestionMarks', () => {
  it('adds a line to the description of a field with an open suggestion', () => {
    const out = withSuggestionMarks({}, [row({})], { position: 'Job title' })
    expect(out.position.description).toBe('Job title\nSuggested by idoc: Head')
  })

  it('keeps other overrides and leaves untouched fields alone', () => {
    const out = withSuggestionMarks({ status: { hidden: true } }, [row({})], {})
    expect(out.status).toEqual({ hidden: true })
    expect(out.position.description).toBe('Suggested by idoc: Head')
  })

  it('a client script description wins as the base', () => {
    const out = withSuggestionMarks({ position: { description: 'From script' } }, [row({})], { position: 'Own' })
    expect(out.position.description).toBe('From script\nSuggested by idoc: Head')
  })

  it('ignores notes and unknown values', () => {
    const out = withSuggestionMarks({}, [
      row({ kind: 'Note', fields: [] }),
      row({ fields: ['dismissal_date', 'status'], proposed_value: { status: 'Gone', dismissal_date: null } }),
    ], {})
    expect(Object.keys(out)).toEqual(['status'])
  })
})
