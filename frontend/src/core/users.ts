/**
 * How a user reference is shown: ``id -> name + avatar`` (#357).
 *
 * References to a user (``owner``, ``modified_by``, Link->User, journals) hold
 * the account's id - a random hash. Anything a person reads shows the full name
 * instead. This is the one client-side directory for that: a reactive cache,
 * filled in batches - every id asked for in the same tick goes in one request
 * (``users_display_api``) - and seeded by responses that already carry names
 * (the sidebar bundle, the colleague list, list rows' ``__label``).
 *
 * ``userName(id)`` is safe in a template: it returns what is known now (the id
 * until the name arrives) and schedules the lookup, re-rendering on arrival.
 */
import { reactive } from 'vue'
import { authApi } from '@/core/api/auth-admin'
import type { UserDisplay } from '@/types'

const known = reactive(new Map<string, UserDisplay>())
const queued = new Set<string>()
const inFlight = new Map<string, Promise<void>>()
let flushing: Promise<void> | null = null

/** Remember display data the caller already has (no request). */
export function primeUsers(entries: Iterable<UserDisplay>): void {
  for (const e of entries) {
    if (e?.id) known.set(e.id, { ...known.get(e.id), ...e })
  }
}

async function flush(): Promise<void> {
  await Promise.resolve() // collect every id asked for in this tick
  flushing = null
  const ids = [...queued]
  queued.clear()
  if (!ids.length) return
  const request = authApi
    .usersDisplay(ids)
    .then((found) => primeUsers(Object.values(found ?? {})))
    // Names stay ids (display only) - and are not asked for again on every render.
    .catch(() => primeUsers(ids.filter((id) => !known.has(id)).map((id) => ({ id, name: id }))))
    .finally(() => { for (const id of ids) inFlight.delete(id) })
  for (const id of ids) inFlight.set(id, request)
  await request
}

/** Fetch whatever of *ids* is not known yet (batched); resolves when they are. */
export function ensureUsers(ids: Iterable<string | null | undefined>): Promise<void> {
  const waits: Promise<void>[] = []
  for (const id of ids) {
    if (!id || known.has(id)) continue
    const pending = inFlight.get(id)
    if (pending) {
      waits.push(pending)
      continue
    }
    queued.add(id)
  }
  if (queued.size) {
    flushing ??= flush()
    waits.push(flushing)
  }
  return Promise.all(waits).then(() => undefined)
}

/** Display data for *id*, if known - schedules the lookup otherwise. */
export function userInfo(id: string | null | undefined): UserDisplay | undefined {
  if (!id) return undefined
  const hit = known.get(id)
  if (!hit) void ensureUsers([id])
  return hit
}

/** The user's full name; the id itself until it is known, ``—`` for none. */
export function userName(id: string | null | undefined): string {
  if (!id) return '—'
  return userInfo(id)?.name || id
}

export function userEmail(id: string | null | undefined): string | null {
  return userInfo(id)?.email ?? null
}

export function userAvatar(id: string | null | undefined): string | null {
  return userInfo(id)?.avatar ?? null
}

/** Up to two initials of the user's name (``?`` for none). */
export function userInitials(id: string | null | undefined): string {
  const parts = (id ? userName(id) : '').split(/[\s@.]+/).filter(Boolean)
  return ((parts[0]?.[0] ?? '?') + (parts[1]?.[0] ?? '')).toUpperCase()
}

/** ``id -> name`` for *ids*, once fetched - for code that is not a template. */
export async function resolveUserNames(ids: Iterable<string | null | undefined>): Promise<Record<string, string>> {
  const list = [...ids].filter((i): i is string => !!i)
  await ensureUsers(list)
  return Object.fromEntries(list.map((id) => [id, known.get(id)?.name || id]))
}

/** Test hook: forget everything. */
export function _resetUsers(): void {
  known.clear()
  queued.clear()
  inFlight.clear()
  flushing = null
}
