import type { DocField } from '@/types'

/** A longer scale is shown as a plain number: nobody counts twenty stars. */
export const MAX_DRAWN = 10

/** The top of a Rating field's scale - its `max_value`, 5 by default. */
export function ratingMax(field: Partial<Pick<DocField, 'max_value'>>): number {
  return Math.max(1, Math.round(field.max_value ?? 5))
}
