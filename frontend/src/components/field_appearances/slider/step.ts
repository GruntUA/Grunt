import { getStorageClass } from '@/core/fieldRegistry'
import type { DocField } from '@/types'

/** One step of the slider: what the field can store, or a hundredth of its range. */
export function sliderStep(field: DocField): number {
  if (getStorageClass(field.fieldtype) === 'int') return 1
  if (field.precision != null) return 10 ** -field.precision
  return ((field.max_value ?? 0) - (field.min_value ?? 0)) / 100 || 1
}
