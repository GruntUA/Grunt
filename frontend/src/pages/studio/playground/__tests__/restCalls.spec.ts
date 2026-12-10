import { describe, expect, it } from 'vitest'
import { asCurl, createCall, listCall } from '../restCalls'

describe('playground REST calls', () => {
  it('posts the filled-in values only', () => {
    const call = createCall('Sales Order', { title: 'A', qty: 0, note: '', due: null, __perms: {} })
    expect(call).toEqual({ method: 'POST', url: '/api/v1/docs/Sales%20Order', body: { title: 'A', qty: 0 } })
  })

  it('puts the list query in the query string the list endpoint reads', () => {
    const call = listCall('ToDo', {
      filters: { status: 'Open', priority__in: ['High', 'Low'] },
      fields: ['name', 'status'],
      limit: 5,
    })
    const url = new URL(call.url, 'https://x')
    expect(url.pathname).toBe('/api/v1/docs/ToDo')
    expect(url.searchParams.get('filter[status]')).toBe('Open')
    expect(url.searchParams.get('filter[priority__in]')).toBe('High,Low')
    expect(url.searchParams.get('fields')).toBe('name,status')
    expect(url.searchParams.get('per_page')).toBe('5')
    expect(listCall('ToDo', {}).url).toBe('/api/v1/docs/ToDo')
  })

  it('writes a curl command with the body quoted for the shell', () => {
    const curl = asCurl(createCall('ToDo', { description: "it's" }), 'https://erp.example.com')
    expect(curl).toContain("curl -X POST 'https://erp.example.com/api/v1/docs/ToDo'")
    expect(curl).toContain("X-Api-Key: grnt_")
    expect(curl).toContain(`-d '{"description":"it'\\''s"}'`)
  })
})
