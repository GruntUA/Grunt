<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, inject, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ChevronRight, Plus } from '@lucide/vue'

import client from '@/core/api/client'
import { Badge } from '@/components/ui/badge'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import type { DocType, DocConnectionsResult } from '@/types'
import { appUrl, docUrl } from '@/core/workspaceUrl'
import { Button } from '@/components/ui/button'
import { FORM_DASHBOARD, type FormDashboardState } from '@/core/scripting/formDashboard'

const { t } = useI18n()

const dashboardState = inject<FormDashboardState | null>(FORM_DASHBOARD, null)

const props = defineProps<{
  dt: DocType
  document: Record<string, unknown>
  workspace?: string
}>()

const emit = defineEmits<{
  'create-new': [doctype: string, preset: Record<string, unknown>, fieldname: string]
}>()

const result = ref<DocConnectionsResult | null>(null)
const loading = ref(false)

function linkBadge(link: { link_doctype: string; count: number }) {
  const override = dashboardState?.badges?.[link.link_doctype]
  const count = override?.count !== undefined ? override.count : link.count
  const openCount = override?.open_count
  return {
    count,
    openCount,
    display: openCount !== undefined ? `${openCount} / ${count}` : String(count),
  }
}

function docLinkValue(): string {
  const v = props.dt.is_tree ? props.document?.id : (props.document?.name ?? props.document?.id)
  return v ? String(v) : ''
}

// A reply to an earlier document must not overwrite the current one.
let requestSeq = 0

async function load() {
  const seq = ++requestSeq
  const id = docLinkValue()
  if (!id || !props.dt?.name) {
    result.value = null
    loading.value = false
    return
  }
  // Another document's chips (and its "+ New" preset) must not linger meanwhile.
  result.value = null
  loading.value = true
  try {
    const { data } = await client.get(
      '/api/v1/method/grunt.document.connections.get_connections',
      { params: { doctype: props.dt.name, doc_id: props.document?.name ?? id } },
    )
    if (seq === requestSeq) result.value = data?.data ?? null
  } catch {
    if (seq === requestSeq) result.value = null
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

watch(() => [props.dt?.name, props.document?.name], load, { immediate: true })

type ConnectionLink = DocConnectionsResult['groups'][number]['links'][number]

function listTo(link: ConnectionLink) {
  // Via a child table the list has no field to filter on - the parents by name.
  const query = link.via_child
    ? { 'filter[name__in]': (link.names ?? []).join(',') }
    : { [`filter[${link.fieldname}__eq]`]: docLinkValue() }
  return appUrl({ name: link.link_doctype, workspace: props.workspace, query })
}

/** "+ New": a direct link presets the Link field; a child-table one, the row. */
function canAdd(link: ConnectionLink): boolean {
  return !link.via_child || !!link.preset
}

function handleAdd(link: ConnectionLink) {
  const id = docLinkValue()
  if (!id || !canAdd(link)) return
  emit('create-new', link.link_doctype, link.preset ?? { [link.fieldname]: id }, '')
}

const hasAny = computed(() => (result.value?.groups ?? []).some((g) => g.links.length > 0))

/** Total document count across all links in a group (for the group-level badge). */
function groupTotal(group: { links: { count: number }[] }): number {
  return group.links.reduce((sum, l) => sum + (l.count ?? 0), 0)
}
</script>

<template>
  <div v-if="loading || hasAny" class="flex flex-col gap-3">
    <p v-if="loading" class="text-muted-foreground px-0.5">{{ t('Loading connections…') }}</p>

    <div
      v-for="group in (hasAny ? (result?.groups ?? []) : [])"
      :key="group.name || '_'"
      class="flex flex-col gap-1.5"
    >
      <span
        v-if="group.name"
        class="flex items-center gap-2 font-semibold text-muted-foreground/80 uppercase tracking-wider px-0.5"
      >
        {{ group.name }}
        <Badge
          v-if="groupTotal(group) > 0"
          variant="secondary"
          class="rounded-md font-mono text-xs h-4.5 px-1.5 min-w-[20px] flex items-center justify-center bg-muted/50 border-none normal-case tracking-normal"
        >
          {{ groupTotal(group) }}
        </Badge>
      </span>

      <div class="flex flex-wrap gap-2">
        <Collapsible
          v-for="link in group.links"
          :key="link.link_doctype + link.fieldname"
          class="bg-background border border-border/80 rounded-lg overflow-hidden"
        >
          <div class="inline-flex items-center gap-2.5 px-3 py-1.5 group/link">
            <CollapsibleTrigger
              :disabled="!linkBadge(link).count"
              class="flex items-center gap-2.5 disabled:cursor-default"
            >
              <ChevronRight
                class="size-3 text-muted-foreground/50 transition-transform data-[disabled]:opacity-0 [[data-state=open]_&]:rotate-90"
              />
              <span
                class="font-semibold text-muted-foreground uppercase tracking-wider group-hover/link:text-primary transition-colors"
              >
                {{ link.label }}
              </span>
              <Badge
                variant="secondary"
                class="rounded-md font-mono text-xs h-4.5 px-1.5 min-w-[20px] flex items-center justify-center bg-muted/50 border-none"
              >
                {{ linkBadge(link).display }}
              </Badge>
            </CollapsibleTrigger>

            <Button
              v-if="canAdd(link)"
              type="button"
              variant="ghost"
              size="icon-xs"
              class="-mr-1 text-muted-foreground"
              :title="t('New {doctype}', { doctype: link.link_doctype })"
              :aria-label="t('New {doctype}', { doctype: link.link_doctype })"
              @click="handleAdd(link)"
            >
              <Plus />
            </Button>
          </div>

          <CollapsibleContent>
            <div class="flex flex-col border-t border-border/60 bg-muted/20 px-1 py-1">
              <RouterLink
                v-for="row in link.preview"
                :key="row.name"
                :to="docUrl(link.link_doctype, row.name, workspace)"
                class="flex items-center gap-2 px-2 py-1.5 rounded-md hover:bg-background no-underline text-foreground"
              >
                <ChevronRight class="size-3 text-muted-foreground/40" />
                <span class="truncate">{{ row.title }}</span>
              </RouterLink>
              <RouterLink
                v-if="link.count > link.preview.length"
                :to="listTo(link)"
                class="px-2 py-1.5 text-primary hover:underline no-underline"
              >
                {{ t('View all {n}', { n: String(link.count) }) }} →
              </RouterLink>
            </div>
          </CollapsibleContent>
        </Collapsible>
      </div>
    </div>
  </div>
</template>
