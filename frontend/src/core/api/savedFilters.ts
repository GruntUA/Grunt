import { call } from '@/core/api/call'
import type { ActiveFilter } from '@/types'

export type FilterSharing = 'Nobody' | 'Roles' | 'Everyone'

/** A saved set of list filters (grunt/api/v1/saved_filters.py). */
export interface SavedFilter {
  name: string
  title: string
  filters: ActiveFilter[]
  shared_with: FilterSharing
  roles: string[]
  /** The current user's own - only they change or delete it. */
  mine: boolean
  /** Shipped by an app (`app`) as a standard record - nobody deletes it from the list. */
  standard?: boolean
  app?: string | null
}


export const savedFiltersApi = {
  /** The user's own filters on `doctype` and those shared with them. */
  list: async (doctype: string): Promise<SavedFilter[]> =>
    (await call('grunt.api.v1.saved_filters.list_saved_filters', { doctype })) ?? [],

  /** Create, or replace the user's filter of the same title. */
  save: async (
    doctype: string,
    title: string,
    filters: ActiveFilter[],
    sharedWith: FilterSharing = 'Nobody',
    roles: string[] = [],
  ): Promise<SavedFilter> =>
    (await call('grunt.api.v1.saved_filters.save_saved_filter', { doctype, title, filters, shared_with: sharedWith, roles })),

  remove: async (name: string): Promise<void> => {
    await call('grunt.api.v1.saved_filters.delete_saved_filter', { name })
  },
}
