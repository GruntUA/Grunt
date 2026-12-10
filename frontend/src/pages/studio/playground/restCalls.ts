/**
 * The REST requests the DocType playground's actions stand for - shown so the
 * administrator can repeat them from an integration (see grunt.api.v1.docs).
 */

export interface ListQuery {
  filters?: Record<string, unknown> | null
  fields?: string[]
  order_by?: string | null
  order?: 'asc' | 'desc' | null
  limit?: number | null
}

export interface RestCall {
  method: 'GET' | 'POST'
  url: string
  body?: Record<string, unknown>
}

const base = (doctype: string) => `/api/v1/docs/${encodeURIComponent(doctype)}`

/** Values the document never sends: the form's own computed keys. */
function payload(doc: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(doc).filter(([k, v]) => !k.startsWith('__') && v !== undefined && v !== null && v !== ''),
  )
}

export function createCall(doctype: string, doc: Record<string, unknown>): RestCall {
  return { method: 'POST', url: base(doctype), body: payload(doc) }
}

export function listCall(doctype: string, query: ListQuery): RestCall {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query.filters ?? {})) {
    params.append(`filter[${key}]`, Array.isArray(value) ? value.join(',') : String(value))
  }
  if (query.fields?.length) params.append('fields', query.fields.join(','))
  if (query.order_by) params.append('sort_by', query.order_by)
  if (query.order) params.append('sort_order', query.order)
  if (query.limit) params.append('per_page', String(query.limit))
  const search = params.toString()
  return { method: 'GET', url: search ? `${base(doctype)}?${search}` : base(doctype) }
}

/** The call as a curl command against *origin*, with an API key placeholder. */
export function asCurl(call: RestCall, origin: string): string {
  const quote = (s: string) => `'${s.replace(/'/g, `'\\''`)}'`
  const lines = [`curl -X ${call.method} ${quote(origin + call.url)}`, `  -H 'X-Api-Key: grnt_…'`]
  if (call.body) {
    lines.push(`  -H 'Content-Type: application/json'`, `  -d ${quote(JSON.stringify(call.body))}`)
  }
  return lines.join(' \\\n')
}
