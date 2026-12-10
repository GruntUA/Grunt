import { call } from '@/core/api/call'


/** An open ChangeSuggestion of a document (grunt.integrations.suggestions.list_for). */
export interface ChangeSuggestion {
  name: string
  kind: 'Update' | 'Create' | 'Note'
  fields: string[]
  labels: Record<string, string>
  current_value: Record<string, unknown> | null
  proposed_value: Record<string, unknown> | null
  note: string | null
  source: string
  /** The source's app title («айДок»), for showing. */
  source_title?: string
  created_at: string
}

export interface AcceptResult {
  accepted: string[]
  stale: string[]
  errors: Record<string, string>
}

export const suggestionsApi = {
  listFor: (doctype: string, name: string): Promise<ChangeSuggestion[]> =>
    call('grunt.integrations.suggestions.list_for', { doctype, name }),
  accept: (names: string[]): Promise<AcceptResult> =>
    call('grunt.integrations.suggestions.accept', { names }),
  reject: (names: string[]): Promise<number> =>
    call('grunt.integrations.suggestions.reject', { names }),
}
