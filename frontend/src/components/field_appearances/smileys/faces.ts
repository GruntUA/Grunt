import { Angry, Frown, Laugh, Meh, Smile } from '@lucide/vue'

/** Worst to best. */
export const FACES = [Angry, Frown, Meh, Smile, Laugh]

/** Which of the five faces stands for `n` on a scale of `max`. */
export function faceIndex(n: number, max: number): number {
  if (max <= 1) return FACES.length - 1
  const index = Math.round(((n - 1) / (max - 1)) * (FACES.length - 1))
  return Math.min(Math.max(index, 0), FACES.length - 1)
}
