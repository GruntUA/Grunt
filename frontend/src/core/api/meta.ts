import { call } from '@/core/api/call'
import type { DocType, DocTypeSummary } from '@/types'

export interface ValidatorInfo { name: string; label: string; field_types: string[] }

export interface DocTypeTableInfo {
  doctype: string
  table_name: string
  dialect: string
  exists: boolean
  row_count: number | null
  table_bytes: number | null
  index_bytes: number | null
  total_bytes: number | null
  reclaimable_bytes: number | null
  reclaim_scope: 'table' | 'database' | null
  size_supported: boolean
  dead_tuples?: number
}

export interface DocTypeCompactResult {
  doctype: string
  table_name: string
  dialect: string
  scope: 'table' | 'database'
  command?: string
  before_bytes: number | null
  after_bytes: number | null
  freed_bytes: number | null
}

export const metaApi = {
  list: (module?: string): Promise<DocTypeSummary[]> =>
    call('grunt.api.v1.meta.list_doctypes', { module }),

  get: (name: string): Promise<DocType> =>
    call('grunt.api.v1.meta.get_doctype', { name }),

  listValidators: (): Promise<ValidatorInfo[]> =>
    call('grunt.api.v1.meta.list_validators'),

  delete: (name: string) =>
    call('grunt.api.v1.meta.delete_doctype', { name }),

  sync: (name: string) =>
    call('grunt.api.v1.meta.sync_doctype', { name }),

  tableInfo: (name: string): Promise<DocTypeTableInfo> =>
    call('grunt.api.v1.meta.table_info', { name }),

  compactTable: (name: string): Promise<DocTypeCompactResult> =>
    call('grunt.api.v1.meta.compact_table', { name }),
}
