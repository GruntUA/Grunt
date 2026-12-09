<script setup lang="ts">
/**
 * Banners at the top of Desk: maintenance mode (not dismissible) and the
 * system announcements shown now (SystemAnnouncement). Reads the status at
 * start, on the realtime events and when the WebSocket comes back.
 */
import { onMounted, onUnmounted, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Info, OctagonAlert, TriangleAlert, Wrench, X } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { useNotifications } from '@/core/composables/useNotifications'
import { useMaintenanceStore } from '@/stores/maintenance'

const { t } = useI18n()
const store = useMaintenanceStore()
const { onUserEvent, offUserEvent, wsConnected } = useNotifications()

function refresh() {
  store.refresh().catch(() => {
    // the next event, reconnect or refused write tells again
  })
}

const EVENTS = ['maintenance', 'system_announcements'] as const

onMounted(() => {
  refresh()
  for (const event of EVENTS) onUserEvent(event, refresh)
})
onUnmounted(() => {
  for (const event of EVENTS) offUserEvent(event, refresh)
})
// Events sent while the connection was down (a restart during an update) are lost.
watch(wsConnected, (connected, was) => {
  if (connected && was === false) refresh()
})

const ICONS = { Critical: OctagonAlert, Warning: TriangleAlert, Info } as const
function icon(level: string) {
  return ICONS[level as keyof typeof ICONS] ?? Info
}
</script>

<template>
  <!-- Bounded: long or many banners scroll here instead of pushing the page out of view -->
  <div
    v-if="store.active || store.visibleAnnouncements.length"
    class="flex max-h-[40dvh] shrink-0 flex-col gap-2 overflow-y-auto p-2"
  >
    <Alert v-if="store.active" variant="destructive" data-testid="maintenance-banner">
      <Wrench />
      <AlertTitle>{{ t('Maintenance mode: view only') }}</AlertTitle>
      <AlertDescription>
        {{ store.message || t('Changes cannot be saved while maintenance is in progress') }}
      </AlertDescription>
    </Alert>
    <Alert
      v-for="a in store.visibleAnnouncements"
      :key="a.name"
      :variant="a.level === 'Critical' ? 'destructive' : 'default'"
      :data-testid="`announcement-${a.name}`"
    >
      <component :is="icon(a.level)" />
      <AlertDescription>
        <div class="flex w-full items-start gap-2">
          <span class="flex-1 whitespace-pre-line">{{ a.message }}</span>
          <Button v-if="a.dismissible" variant="ghost" size="icon-sm" :aria-label="t('Close')" @click="store.dismiss(a)">
            <X />
          </Button>
        </div>
      </AlertDescription>
    </Alert>
  </div>
</template>
