/**
 * A field with an open change suggestion says so under its label: the
 * suggestion's line is added to the field's description (on top of what a
 * client script set), so the form needs no renderer of its own for it.
 */
import i18n from '@/plugins/i18n'
import type { ChangeSuggestion } from '@/core/api/suggestions'

type Overrides = Record<string, Record<string, unknown>>

export function withSuggestionMarks(
  overrides: Overrides,
  rows: ChangeSuggestion[],
  descriptions: Record<string, string | null | undefined>,
): Overrides {
  const out: Overrides = { ...overrides }
  for (const s of rows) {
    if (s.kind !== 'Update') continue
    for (const f of s.fields) {
      const value = s.proposed_value?.[f]
      if (value == null) continue
      const line = i18n.global.t('Suggested by {source}: {value}', { source: s.source, value: String(value) })
      const base = (out[f]?.description as string | undefined) ?? descriptions[f] ?? ''
      out[f] = { ...out[f], description: base ? `${base}\n${line}` : line }
    }
  }
  return out
}
