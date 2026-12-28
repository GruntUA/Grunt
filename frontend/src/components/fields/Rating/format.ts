import type { ValueFormatter } from '@/core/formatValue'
import { MAX_DRAWN, ratingMax } from './scale'

/** `★★★½☆ 3.5` on the field's scale. Anything outside it (e.g. a report total) stays a number. */
const format: ValueFormatter = (value, field) => {
  const n = Number(value)
  const max = ratingMax(field)
  if (Number.isNaN(n) || n < 0 || n > max || max > MAX_DRAWN) return String(value)
  const full = Math.floor(n)
  const half = n - full >= 0.5
  return '★'.repeat(full) + (half ? '½' : '') + '☆'.repeat(max - full - (half ? 1 : 0)) + ` ${n}`
}

export default format
