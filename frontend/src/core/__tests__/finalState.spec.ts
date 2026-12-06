import { describe, expect, it } from 'vitest'
import type { DocType } from '@/types'
import { inFinalState } from '../finalState'

const dt = { name: 'Ticket', fields: [], workflow_state_field: 'status', workflow_final_states: ['Closed'] } as unknown as DocType

describe('inFinalState', () => {
  it('is true only in a final state of the workflow', () => {
    expect(inFinalState(dt, { status: 'Closed' })).toBe(true)
    expect(inFinalState(dt, { status: 'Open' })).toBe(false)
    expect(inFinalState(dt, { status: null })).toBe(false)
    expect(inFinalState(dt, null)).toBe(false)
  })

  it('is false without a workflow', () => {
    const plain = { name: 'Note', fields: [] } as unknown as DocType
    expect(inFinalState(plain, { status: 'Closed' })).toBe(false)
  })
})
