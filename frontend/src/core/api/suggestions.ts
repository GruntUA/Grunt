import client from './client'

const BASE = '/api/v1/method/grunt.integrations.suggestions'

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
    client.get(`${BASE}.list_for`, { params: { doctype, name } }).then(r => r.data.data),
  accept: (names: string[]): Promise<AcceptResult> =>
    client.post(`${BASE}.accept`, { names }).then(r => r.data.data),
  reject: (names: string[]): Promise<number> =>
    client.post(`${BASE}.reject`, { names }).then(r => r.data.data),
}
