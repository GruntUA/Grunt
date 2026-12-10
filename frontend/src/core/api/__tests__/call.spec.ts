import { beforeEach, describe, expect, it, vi } from 'vitest'

const request = vi.fn()
vi.mock('@/core/api/client', () => ({ default: { request: (cfg: unknown) => request(cfg) } }))

import { ApiError, call, _resetLearnedVerbs } from '../call'

function httpError(status: number, body: unknown, headers: Record<string, string> = {}) {
  return Object.assign(new Error(`HTTP ${status}`), { response: { status, data: body, headers } })
}

describe('call', () => {
  beforeEach(() => {
    request.mockReset()
    _resetLearnedVerbs()
  })

  it('uses GET from the registry with JSON-encoded list params', async () => {
    request.mockResolvedValue({ data: { success: true, data: { ok: 1 } } })
    // a GET method of the core (methods.generated.json)
    const out = await call('grunt.api.v1.search.global_search', { q: 'x', doctypes: ['A', 'B'], skip: null } as never)
    expect(out).toEqual({ ok: 1 })
    const cfg = request.mock.calls[0][0]
    expect(cfg.method).toBe('GET')
    expect(cfg.url).toBe('/api/v1/method/grunt.api.v1.search.global_search')
    expect(cfg.params).toEqual({ q: 'x', doctypes: '["A","B"]' })
    expect(cfg.data).toBeUndefined()
  })

  it('sends POST methods with a JSON body and unwraps the data envelope', async () => {
    request.mockResolvedValue({ data: { success: true, data: [1, 2] } })
    const out = await call('some.unknown.method', { a: { b: 1 } })
    expect(out).toEqual([1, 2])
    const cfg = request.mock.calls[0][0]
    expect(cfg.method).toBe('POST')
    expect(cfg.data).toEqual({ a: { b: 1 } })
    expect(cfg.params).toBeUndefined()
  })

  it('throws ApiError with code, status and message', async () => {
    request.mockRejectedValue(
      httpError(403, { success: false, error: { code: 'FORBIDDEN', message: 'Не дозволено', details: [1] } }),
    )
    const err = await call('some.method').catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err).toBeInstanceOf(Error)
    expect(err.status).toBe(403)
    expect(err.code).toBe('FORBIDDEN')
    expect(err.message).toBe('Не дозволено')
    expect(err.details).toEqual([1])
    // the raw answer, for handlers that read it as before
    expect(err.response.status).toBe(403)
    expect(err.response.data.error.code).toBe('FORBIDDEN')
  })

  it('reads a plain FastAPI detail too', async () => {
    request.mockRejectedValue(httpError(404, { detail: 'Not found' }))
    const err = await call('some.method').catch((e) => e)
    expect(err.code).toBe('HTTP_404')
    expect(err.message).toBe('Not found')
  })

  it('unknown method retries once on 405 using Allow and caches the verb', async () => {
    request
      .mockRejectedValueOnce(httpError(405, { error: { code: 'METHOD_NOT_ALLOWED', message: 'x' } }, { allow: 'GET' }))
      .mockResolvedValue({ data: { data: 'ok' } })
    expect(await call('my_script', { n: 1 })).toBe('ok')
    expect(request.mock.calls.map((c) => c[0].method)).toEqual(['POST', 'GET'])
    expect(request.mock.calls[1][0].params).toEqual({ n: 1 })
    await call('my_script')
    expect(request.mock.calls[2][0].method).toBe('GET')
  })

  it('does not loop on a second 405', async () => {
    const e405 = httpError(405, { error: { code: 'METHOD_NOT_ALLOWED', message: 'x' } }, { allow: 'GET' })
    request.mockRejectedValue(e405)
    const err = await call('other_script').catch((e) => e)
    expect(err.status).toBe(405)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('a network failure becomes an ApiError with status 0', async () => {
    request.mockRejectedValue(new Error('Network Error'))
    const err = await call('some.method').catch((e) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err.status).toBe(0)
    expect(err.message).toBe('Network Error')
    expect(err.response).toBeUndefined()
  })
})
