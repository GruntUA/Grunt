import type { DocType } from '@/types'

/**
 * The document is in a final state of its DocType's workflow - its
 * `required_on_final` fields count as required then (the server checks it the
 * same way, grunt/workflow/guard.py).
 */
export function inFinalState(dt: DocType | null | undefined, doc: Record<string, unknown> | null | undefined): boolean {
  const field = dt?.workflow_state_field
  const finals = dt?.workflow_final_states
  if (!field || !finals?.length || !doc) return false
  const state = doc[field]
  return state != null && finals.includes(String(state))
}
