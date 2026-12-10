/**
 * Who a document version is shown as when an integration took part
 * (``DocVersion.source``): the integration itself for its own writes, the
 * person "via" it when they accepted its suggestion.
 */
import i18n from '@/plugins/i18n'

/** The user id of writes no person made (``grunt.auth.constants.SYSTEM_USER_ID``). */
export const SYSTEM_USER_ID = 'system'

export function actorLabel(name: string, user: string | null | undefined, source?: string | null): string {
  if (!source) return name
  if (!user || user === SYSTEM_USER_ID) return source
  return i18n.global.t('{name}, via {source}', { name, source })
}
