/**
 * Maintenance mode and system announcements (``grunt.site.maintenance_api``).
 *
 * The server tells connected clients to read the status again (realtime events
 * ``maintenance`` / ``system_announcements``, see SystemBanners.vue); a write
 * refused with 503 ``MAINTENANCE`` turns the mode on here at once, in case the
 * WebSocket was down. Announcement periods are checked on the client against a
 * clock that ticks every 30 s, so a banner appears and goes without a reload.
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { call } from '@/core/api/call'
import { toast } from '@/core/composables/useToast'
import i18n from '@/plugins/i18n'

export interface SystemAnnouncement {
  name: string
  message: string
  level: 'Info' | 'Warning' | 'Critical' | string
  dismissible: boolean
  show_from: string | null
  show_until: string | null
  modified: string | null
}

interface MaintenanceStatus {
  active: boolean
  message: string
  enabled_at: string | null
  source: string | null
  announcements: SystemAnnouncement[]
}

const DISMISSED_KEY = 'grunt.dismissedAnnouncements'
const TICK_MS = 30_000

function dismissKey(a: SystemAnnouncement): string {
  return `${a.name}@${a.modified ?? ''}`
}

function readDismissed(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]')
    return Array.isArray(raw) ? raw.filter((k): k is string => typeof k === 'string') : []
  } catch {
    return []
  }
}

function writeDismissed(keys: string[]) {
  try {
    localStorage.setItem(DISMISSED_KEY, JSON.stringify(keys))
  } catch {
    // storage unavailable - closed for this tab only
  }
}

export const useMaintenanceStore = defineStore('maintenance', () => {
  const active = ref(false)
  const message = ref('')
  const announcements = ref<SystemAnnouncement[]>([])
  const dismissed = ref<string[]>(readDismissed())
  const now = ref(Date.now())
  let timer: ReturnType<typeof setInterval> | null = null
  // Refreshes may overlap (mount, events, reconnect): only the latest answer
  // counts, and none started before a refused write (markActive).
  let generation = 0

  function startClock() {
    if (timer === null) timer = setInterval(() => { now.value = Date.now() }, TICK_MS)
  }

  const visibleAnnouncements = computed(() =>
    announcements.value.filter((a) => {
      if (a.show_from && Date.parse(a.show_from) > now.value) return false
      if (a.show_until && Date.parse(a.show_until) < now.value) return false
      return !(a.dismissible && dismissed.value.includes(dismissKey(a)))
    }),
  )

  async function refresh(): Promise<void> {
    const mine = ++generation
    const status = await call<MaintenanceStatus>('grunt.site.maintenance_api.get_status')
    if (mine !== generation) return
    active.value = Boolean(status?.active)
    message.value = status?.message ?? ''
    announcements.value = status?.announcements ?? []
    now.value = Date.now()
    startClock()
    // Forget closed announcements that are gone (or changed).
    const current = new Set(announcements.value.map(dismissKey))
    const kept = dismissed.value.filter((k) => current.has(k))
    if (kept.length !== dismissed.value.length) {
      dismissed.value = kept
      writeDismissed(kept)
    }
  }

  function markActive(text: string) {
    generation++
    active.value = true
    if (text) message.value = text
  }

  function dismiss(a: SystemAnnouncement) {
    if (!a.dismissible) return
    const key = dismissKey(a)
    if (dismissed.value.includes(key)) return
    dismissed.value = [...dismissed.value, key]
    writeDismissed(dismissed.value)
  }

  return { active, message, announcements, visibleAnnouncements, refresh, markActive, dismiss }
})

/**
 * A write refused because the site is in maintenance mode (503 ``MAINTENANCE``):
 * turn the mode on in the client and say so once - instead of the generic
 * server-error handling. ``false`` - not such an error.
 */
export function handleMaintenanceError(error: unknown): boolean {
  const response = (error as { response?: { status?: number; data?: { error?: { code?: string; message?: string } } } })
    ?.response
  if (response?.status !== 503 || response.data?.error?.code !== 'MAINTENANCE') return false
  const store = useMaintenanceStore()
  const wasActive = store.active
  store.markActive('')
  if (!wasActive) {
    const t = i18n.global.t
    toast.warning(t('Changes cannot be saved while maintenance is in progress'), t('Maintenance mode'))
  }
  return true
}
