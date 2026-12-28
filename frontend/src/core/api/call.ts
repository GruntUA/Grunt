/**
 * `call(name, args)` - the one way to call a whitelisted server method.
 *
 * The HTTP method comes from what the method declares (`@whitelist(method=...)`),
 * read from the `methods.generated.json` registries `grunt app types` writes
 * for the core and every app: GET/DELETE send the arguments in the query
 * string (lists and objects as JSON), POST/PUT as a JSON body. The `data` of
 * the answer is returned; a failure is thrown as an {@link ApiError}.
 *
 * A name in no registry (a Server Script of type API) goes as POST; when the
 * server answers 405 with an `Allow`, the call is repeated once with that
 * method, which is remembered for the next call.
 *
 * ```ts
 * import { call } from '@/core/api'
 * const { templates } = await call('letter.api.list_recipient_templates')
 * await call('letter.api.send_outgoing_email', { name: doc.name })
 * ```
 */
import client from './client'
import type { ArgsParam, MethodName, MethodResult, UnknownMethod } from '@/core/scripting/types'

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'DELETE'

const registries = import.meta.glob<Record<string, HttpMethod>>(
  ['@/core/scripting/methods.generated.json', '@apps/*/*/methods.generated.json'],
  { eager: true, import: 'default' },
)
const declared = new Map<string, HttpMethod>(
  Object.values(registries).flatMap((r) => Object.entries(r)),
)
/** Methods outside the registries, after the server named theirs (405 `Allow`). */
const learned = new Map<string, HttpMethod>()

/** Forget what 405 answers taught (tests). */
export function _resetLearnedVerbs(): void {
  learned.clear()
}

/** The HTTP answer a failed call got (none for a network failure). */
export interface ApiErrorResponse {
  status: number
  data: unknown
  headers: Record<string, string>
}

/** A failed call: the server's error `code` and `message` (or the network's). */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details?: unknown
  /** The raw answer - its body and headers, for a handler that needs more. */
  readonly response?: ApiErrorResponse

  constructor(
    message: string,
    status: number,
    code: string,
    details?: unknown,
    options?: ErrorOptions & { response?: ApiErrorResponse },
  ) {
    super(message, options)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
    this.response = options?.response
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string; details?: unknown } | string
  detail?: unknown
  message?: string
}

/** Any thrown request error as an {@link ApiError}. */
export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err
  const response = (err as { response?: { status?: number; data?: ErrorBody; headers?: Record<string, string> } })
    ?.response
  const status = response?.status ?? 0
  const body = response?.data
  const error = typeof body?.error === 'object' ? body.error : undefined
  const detail = typeof body?.detail === 'string' ? body.detail : undefined
  const message =
    error?.message ??
    (typeof body?.error === 'string' ? body.error : undefined) ??
    detail ??
    body?.message ??
    (err instanceof Error ? err.message : String(err))
  const code = error?.code ?? (status ? `HTTP_${status}` : 'NETWORK_ERROR')
  const raw = response && { status, data: body, headers: response.headers ?? {} }
  return new ApiError(message, status, code, error?.details, { cause: err, response: raw })
}

/** Query-string values: lists and objects as JSON, `null`/`undefined` left out. */
function queryParams(args: Record<string, unknown>): Record<string, string | number | boolean> {
  const out: Record<string, string | number | boolean> = {}
  for (const [key, value] of Object.entries(args)) {
    if (value === null || value === undefined) continue
    out[key] =
      typeof value === 'object' ? JSON.stringify(value) : (value as string | number | boolean)
  }
  return out
}

async function send(
  name: string,
  method: HttpMethod,
  args: Record<string, unknown>,
  headers?: Record<string, string>,
): Promise<unknown> {
  const inQuery = method === 'GET' || method === 'DELETE'
  const { data } = await client.request({
    url: `/api/v1/method/${name}`,
    method,
    ...(headers && { headers }),
    ...(inQuery ? { params: queryParams(args) } : { data: args }),
  })
  return (data as { data?: unknown } | undefined)?.data
}

function allowed(err: unknown): HttpMethod | undefined {
  const response = (err as { response?: { status?: number; headers?: Record<string, string> } })?.response
  if (response?.status !== 405) return undefined
  const allow = response.headers?.allow ?? response.headers?.Allow
  return (['GET', 'POST', 'PUT', 'DELETE'] as const).find((m) => m === allow)
}

/**
 * A method typed only as returning a ``dict`` (``Record<string, any>``) gives
 * `any` - the caller knows its shape; a TypedDict/dataclass result stays exact.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- see above
export type Loose<T> = T extends (infer U)[] ? Loose<U>[] : string extends keyof T ? any : T

export function call<M extends MethodName>(name: M, ...args: ArgsParam<M>): Promise<Loose<MethodResult<M>>>
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- untyped methods: the caller knows the shape
export function call<T = any, S extends string = string>(
  name: UnknownMethod<S>,
  args?: Record<string, unknown>,
): Promise<T>
export async function call(name: string, args: Record<string, unknown> = {}): Promise<unknown> {
  const known = declared.get(name)
  const method = known ?? learned.get(name) ?? 'POST'
  try {
    return await send(name, method, args)
  } catch (err) {
    const allow = known ? undefined : allowed(err)
    if (allow && allow !== method) {
      learned.set(name, allow)
      try {
        return await send(name, allow, args)
      } catch (again) {
        throw toApiError(again)
      }
    }
    throw toApiError(err)
  }
}

/** {@link call} for a method with a known verb, with request headers of its own. */
export async function callWithHeaders<M extends MethodName>(
  headers: Record<string, string>,
  name: M,
  ...args: ArgsParam<M>
): Promise<Loose<MethodResult<M>>> {
  try {
    const result = await send(name, declared.get(name) ?? 'POST', (args[0] ?? {}) as Record<string, unknown>, headers)
    return result as Loose<MethodResult<M>>
  } catch (err) {
    throw toApiError(err)
  }
}
