<script setup lang="ts">
import { ref, watch, computed, nextTick, onMounted, onUnmounted, defineComponent, useTemplateRef, type Component, type ComponentPublicInstance } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ListboxFilter, injectListboxRootContext } from 'reka-ui'
import { useAuthStore } from '@/stores/auth'
import { useDocTypeStore } from '@/stores/doctype'
import { useAppStore } from '@/stores/app'
import { useUIStore } from '@/stores/ui'
import { call } from '@/core/api/call'
import {
    Search,
    FileText,
    Plus,
    Settings,
    LogOut,
    LayoutGrid,
    FilePlus,
    Zap,
    Activity,
    Equal,
    CircleDot,
    History,
    List,
    X,
} from '@lucide/vue'
import { useShortcut } from '@/core/composables/useShortcuts'
import { useSearchIndexStatus } from '@/core/composables/useSearchIndexStatus'
import SearchIndexProgress from '@/components/search/SearchIndexProgress.vue'
import { useToast } from '@/core/composables/useToast'
import { tryCalc, formatCalcResult } from '@/lib/calc'
import { Dialog, DialogContent, DialogTitle, DialogDescription } from '@/components/ui/dialog'
import { appUrl, docUrl } from '@/core/workspaceUrl'
import type { ResolvedAction } from '@/core/actions'
import { activeForm } from '@/core/activeForm'
import { readRecent, recentTitle, syncRecent, type RecentDoc } from '@/core/recentDocs'
import ActionIcon from '@/components/views/actions/ActionIcon.vue'
import { Command, CommandList, CommandGroup, CommandItem, CommandShortcut } from '@/components/ui/command'
import { Badge } from '@/components/ui/badge'
import { Kbd } from '@/components/ui/kbd'
import { Button } from '@/components/ui/button'
import { formatShortcut } from '@/core/shortcuts'

interface Scope {
    name: string
    label: string
}

interface PaletteItem {
    id: string
    title: string
    category: string
    subtitle?: string
    icon?: Component
    /** A Lucide name instead of `icon` - the form's actions. */
    iconName?: string
    shortcut?: string
    /** Tab narrows the search to this DocType. */
    scope?: Scope
    run: () => unknown
}

const RECENT_SHOWN = 5

const { t } = useI18n()
const toast = useToast()
const router = useRouter()
const auth = useAuthStore()
const dtStore = useDocTypeStore()
const appStore = useAppStore()
const uiStore = useUIStore()
const searchIndex = useSearchIndexStatus(computed(() => uiStore.isCommandPaletteOpen))

const search = ref('')
const results = ref<PaletteItem[]>([])
/** The DocType the search is narrowed to (Tab on a found one). */
const scope = ref<Scope | null>(null)
const searchInput = useTemplateRef<ComponentPublicInstance>('searchInput')
const recentDocs = ref<RecentDoc[]>([])
const loading = ref(false)
const quickCreateOpen = ref(false)

// Global shortcut: Mod+K
useShortcut('Mod+K', () => uiStore.toggleCommandPalette(), { preventDefault: true, allowInInput: true })

// Quick create: Alt+N (⌥N) - browsers reserve Ctrl+N and never deliver it
useShortcut('Alt+N', () => openQuickCreate(), { preventDefault: true })

const handleToggleSearch = () => uiStore.toggleCommandPalette()
const handleOpenQuickCreate = () => openQuickCreate()

onMounted(() => {
    window.addEventListener('toggle-search', handleToggleSearch)
    window.addEventListener('command-palette-open-quick-create', handleOpenQuickCreate)
})

onUnmounted(() => {
    window.removeEventListener('toggle-search', handleToggleSearch)
    window.removeEventListener('command-palette-open-quick-create', handleOpenQuickCreate)
})

function openQuickCreate() {
    uiStore.openCommandPalette()
    quickCreateOpen.value = true
    if (dtStore.doctypes.length === 0) dtStore.loadAll()
}

// Reset transient state when the palette opens; drop quick-create mode on close.
watch(() => uiStore.isCommandPaletteOpen, (open) => {
    if (open) {
        search.value = ''
        results.value = []
        scope.value = null
        void loadRecent()
    } else {
        quickCreateOpen.value = false
    }
})

// The history of the other devices is asked for once; later openings read the
// local copy, which every opened document updates.
let recentSynced = false
async function loadRecent() {
    if (appStore.workspaces.length === 0) await appStore.loadAll().catch(() => {})
    const workspaces = appStore.workspaces.map(w => w.name)
    // readRecent drops the documents of unknown workspaces - here, all of them.
    if (workspaces.length === 0) return
    recentDocs.value = readRecent(workspaces)
    if (recentSynced) return
    recentSynced = true
    const local = JSON.stringify(recentDocs.value)
    await syncRecent()
    recentDocs.value = readRecent(workspaces)
    // A query typed meanwhile was matched against the local copy only.
    if (search.value.trim() && JSON.stringify(recentDocs.value) !== local) void runSearch()
}

async function handleLogout() {
    uiStore.closeCommandPalette()
    await auth.logout()
    router.push('/login')
}

function navigateTo(path: string) {
    uiStore.closeCommandPalette()
    router.push(path)
}

function workspaceOf(doctype: string): string | undefined {
    return appStore.workspaces.find(w => w.items.some((i: any) => i.type === 'DocType' && i.link_to === doctype))?.name
}

const docKey = (doctype: string, id: unknown) => `doc-${doctype}-${id}`

// The open form's buttons, menu and workflow transitions.
function formItem(action: ResolvedAction): PaletteItem {
    const form = activeForm.value
    return {
        id: `form-${action.id}`,
        title: action.label,
        icon: action.icon ? undefined : CircleDot,
        iconName: action.icon,
        shortcut: action.shortcut,
        category: t('This document'),
        run: async () => {
            // Closed first: the action may open a dialog of its own.
            uiStore.closeCommandPalette()
            await nextTick()
            // A found action may be gone by now, or the form replaced by another one.
            if (activeForm.value !== form) return
            await form?.actions.available().find(a => a.id === action.id)?.run()
        },
    }
}

const formActions = computed(() => activeForm.value?.actions.available() ?? [])

const recentItems = computed<PaletteItem[]>(() =>
    recentDocs.value
        .filter(d => !(d.doctype === activeForm.value?.doctype && d.id === activeForm.value.id))
        .filter(d => !scope.value || d.doctype === scope.value.name)
        .map(d => ({
            id: docKey(d.doctype, d.id),
            title: recentTitle(d),
            subtitle: dtStore.doctypes.find(dt => dt.name === d.doctype)?.label || d.doctype,
            icon: History,
            category: t('Recent'),
            run: () => navigateTo(docUrl(d.doctype, d.id, d.workspace)),
        })),
)

const scopeListItem = computed<PaletteItem | null>(() => scope.value && {
    id: 'scope-list',
    title: t('Go to list {label}', { label: scope.value.label }),
    icon: List,
    category: t('DocTypes'),
    run: () => {
        const q = search.value.trim()
        const list = docUrl(scope.value!.name, null, workspaceOf(scope.value!.name))
        navigateTo(q ? `${list}?q=${encodeURIComponent(q)}` : list)
    },
})

// Nothing typed yet.
const startItems = computed<PaletteItem[]>(() => {
    const recent = recentItems.value.slice(0, RECENT_SHOWN)
    if (scopeListItem.value) return [...recent, scopeListItem.value]
    // Rename and delete - only when searched for, not a slip of Enter away.
    const form = formActions.value.filter(a => a.group !== 'danger').map(formItem)
    return [...form, ...recent, ...staticActions.value.map(a => ({ ...a, category: t('Quick actions') }))]
})

function setScope(value: Scope | null) {
    scope.value = value
    search.value = ''
    results.value = []
    void nextTick(() => searchInput.value?.$el.focus())
}

function onSearchKeydown(event: KeyboardEvent) {
    if (event.key === 'Backspace' && scope.value && !search.value) {
        setScope(null)
        return
    }
    if (event.key !== 'Tab' || event.shiftKey) return
    const id = (event.currentTarget as HTMLElement)
        .querySelector<HTMLElement>('[data-slot="command-item"][data-highlighted]')?.dataset.item
    const found = results.value.find(r => r.id === id)?.scope
    if (!found) return
    event.preventDefault()
    event.stopPropagation() // the dialog's focus trap would move on to the tag's button
    setScope(found)
}

const staticActions = computed<PaletteItem[]>(() => [
    { id: 'act-quick-create', title: t('Quick create'), shortcut: 'Alt+N', icon: FilePlus, run: openQuickCreate, category: t('Actions') },
    { id: 'act-new-doctype', title: t('Create new DocType'), icon: Plus, run: () => navigateTo('/grunt/DocType/new'), category: t('Actions') },
    { id: 'act-view-hooks', title: t('View hooks'), icon: Zap, run: () => navigateTo('/grunt/Hook'), category: t('Settings') },
    { id: 'act-activity-log', title: t('Activity log'), icon: Activity, run: () => navigateTo('/grunt/ActivityLog'), category: t('Settings') },
    { id: 'act-settings', title: t('System settings'), icon: Settings, run: () => navigateTo('/grunt/SystemSettings/SystemSettings'), category: t('Actions') },
    { id: 'act-logout', title: t('Log out'), icon: LogOut, run: handleLogout, category: t('Actions') },
])

// DocType list for quick-create mode.
const quickCreateDoctypes = computed(() => {
    const q = search.value.trim().toLowerCase()
    const all = [...dtStore.doctypes].sort((a: any, b: any) => (a.label || a.name).localeCompare(b.label || b.name))
    if (!q) return all
    return all.filter((dt: any) => (dt.label || '').toLowerCase().includes(q) || dt.name.toLowerCase().includes(q))
})

function createDoc(dt: any) {
    navigateTo(docUrl(dt.name, 'new', workspaceOf(dt.name) || appStore.active?.name))
}

// Async search across actions, workspaces, doctypes and indexed documents.
let latestSearch = 0
watch([search, scope], () => runSearch())

async function runSearch() {
    const val = search.value
    const within = scope.value
    const current = ++latestSearch // an earlier query still under way is dropped
    const q = val.trim().toLowerCase()
    if (!q) {
        results.value = []
        loading.value = false
        return
    }

    loading.value = true
    try {
        const matched = within ? [] : await matchEverywhere(val, q)
        const recent = recentItems.value.filter(d => d.title.toLowerCase().includes(q)).slice(0, RECENT_SHOWN)
        matched.push(...recent)

        if (q.length >= 2) {
            const known = new Set(recent.map(d => d.id))
            // Without the server the palette's own matches are still shown.
            const found = await call('grunt.api.v1.search.global_search', within ? { q, doctype: within.name } : { q })
                .catch((err) => {
                    console.error('Search error:', err)
                    return []
                })
            ;(found || []).forEach((d: any) => {
                const docId = d.id || d.name
                const id = docKey(d.doctype, docId)
                if (known.has(id)) return
                matched.push({
                    id,
                    title: d.display_title || d.title || docId,
                    subtitle: d.doctype_label || d.doctype,
                    icon: FileText,
                    category: t('Documents'),
                    run: () => navigateTo(docUrl(d.doctype, docId, workspaceOf(d.doctype))),
                })
            })
        }

        if (current === latestSearch) results.value = matched
    } catch (err) {
        console.error('Search error:', err)
    } finally {
        if (current === latestSearch) loading.value = false
    }
}

/** Everything but documents: the calculator, actions, apps and DocTypes. */
async function matchEverywhere(val: string, q: string): Promise<PaletteItem[]> {
    const matched: PaletteItem[] = []

    // Inline calculator: "2+2*2" or "=2+2*2" -> "= 6" (select to copy).
    const calcExpr = val.trim().replace(/^=\s*/, '')
    const calc = tryCalc(calcExpr)
    if (calc !== null) {
        const answer = formatCalcResult(calc)
        matched.push({
            id: 'calc-result',
            title: `${calcExpr} = ${answer}`,
            subtitle: t('Copy result'),
            icon: Equal,
            category: t('Calculator'),
            run: () => {
                void navigator.clipboard?.writeText(answer).catch(() => {})
                toast.success(`${calcExpr} = ${answer}`, t('Copied'))
                uiStore.closeCommandPalette()
            },
        })
    }

    formActions.value.forEach(a => {
        if (a.label.toLowerCase().includes(q)) matched.push(formItem(a))
    })
    staticActions.value.forEach(a => {
        if (a.title.toLowerCase().includes(q)) matched.push(a)
    })

    if (appStore.workspaces.length === 0) await appStore.loadAll().catch(() => {})
    appStore.workspaces.forEach(ws => {
        if (ws.label.toLowerCase().includes(q) || ws.name.toLowerCase().includes(q)) {
            matched.push({
                id: `ws-${ws.name}`,
                title: ws.label,
                icon: LayoutGrid,
                category: t('Apps'),
                run: () => navigateTo(appUrl({ type: 'Workspace', name: ws.name })),
            })
        }
    })

    if (dtStore.doctypes.length === 0) await dtStore.loadAll().catch(() => {})
    dtStore.doctypes.forEach((dt: any) => {
        if (dt.label.toLowerCase().includes(q) || dt.name.toLowerCase().includes(q)) {
            matched.push({
                id: `dt-${dt.name}`,
                title: dt.label,
                subtitle: t('Go to list {label}', { label: dt.label }),
                icon: FilePlus,
                category: t('DocTypes'),
                scope: { name: dt.name, label: dt.label },
                run: () => navigateTo(docUrl(dt.name, null, workspaceOf(dt.name))),
            })
        }
    })

    return matched
}

const nothingFound = computed(() => !!search.value.trim() && !loading.value && results.value.length === 0)

const shownItems = computed<PaletteItem[]>(() => {
    if (!search.value.trim()) return startItems.value
    return nothingFound.value && scopeListItem.value ? [scopeListItem.value] : results.value
})

const groups = computed(() => {
    const byCategory = new Map<string, PaletteItem[]>()
    for (const item of shownItems.value) {
        const items = byCategory.get(item.category)
        if (items) items.push(item)
        else byCategory.set(item.category, [item])
    }
    return byCategory
})

// Keyboard navigation is the Command (reka Listbox) itself. The search box is
// the bare ListboxFilter rather than <CommandInput>: CommandInput drives the
// Command's client-side text filter, which would hide server hits that don't
// contain the query (fuzzy/field matches, calculator results). Results arrive
// after typing, so the first one is re-highlighted whenever the list changes -
// Enter then opens it.
const flatList = computed<unknown[]>(() => quickCreateOpen.value ? quickCreateDoctypes.value : shownItems.value)

const placeholder = computed(() => {
    if (quickCreateOpen.value) return t('Select DocType to create a new record')
    if (scope.value) return t('Search in {label}', { label: scope.value.label })
    return t('Search documents, apps or actions…')
})

const HighlightFirst = defineComponent({
    props: { items: { type: Array, required: true } },
    setup(props) {
        const listbox = injectListboxRootContext()
        watch(() => props.items, () => { nextTick(() => listbox.highlightFirstItem()) }, { immediate: true })
        return () => null
    },
})
</script>

<template>
    <Dialog :open="uiStore.isCommandPaletteOpen" @update:open="(v) => { if (!v) uiStore.closeCommandPalette() }">
        <DialogContent class="max-w-xl overflow-hidden p-0" :show-close-button="false">
            <DialogTitle class="sr-only">{{ t('Search documents, apps or actions…') }}</DialogTitle>
            <DialogDescription class="sr-only">{{ t('Search documents, apps or actions…') }}</DialogDescription>

            <Command @keydown.capture="onSearchKeydown">
                <HighlightFirst :items="flatList" />
                <div data-slot="command-input-wrapper" class="flex h-11 items-center gap-2 border-b px-3">
                    <Search class="size-4 shrink-0 opacity-50" />
                    <Badge v-if="scope" variant="secondary" class="max-w-40 shrink-0 gap-1" data-scope-tag>
                        <span class="truncate">{{ scope.label }}</span>
                        <button type="button" :aria-label="t('Search everywhere')" @click="setScope(null)">
                            <X class="size-3" />
                        </button>
                    </Badge>
                    <ListboxFilter ref="searchInput" v-model="search" auto-focus
                        :placeholder="placeholder"
                        class="placeholder:text-muted-foreground flex h-10 w-full rounded-md bg-transparent py-3 text-sm outline-hidden" />
                    <Kbd>Esc</Kbd>
                </div>
                <SearchIndexProgress v-if="searchIndex.rebuilding.value" class="border-b px-3 py-2"
                    :percent="searchIndex.percent.value" :done="searchIndex.done.value" :total="searchIndex.total.value" />

                <CommandList class="max-h-[400px]">
                    <div v-if="loading && results.length === 0"
                        class="py-6 text-center text-sm text-muted-foreground">
                        {{ t('Searching…') }}
                    </div>

                    <CommandGroup v-if="quickCreateOpen" :heading="t('Quick create')">
                        <CommandItem v-for="dt in quickCreateDoctypes" :key="dt.name" :value="`qc-${dt.name}`" @select="createDoc(dt)">
                            <FilePlus />
                            <span>{{ dt.label || dt.name }}</span>
                        </CommandItem>
                    </CommandGroup>

                    <template v-else>
                        <div v-if="nothingFound"
                            class="px-3 py-6 text-center text-sm text-muted-foreground">
                            {{ t('Nothing found for') }} "{{ search }}"
                            <p v-if="scope" class="mt-1 text-xs">
                                {{ t('A DocType left out of the global search is searched only in its list.') }}
                            </p>
                        </div>
                        <CommandGroup v-for="[category, items] in groups" :key="category" :heading="category">
                            <CommandItem v-for="item in items" :key="item.id" :value="item.id" :data-item="item.id" @select="item.run()">
                                <ActionIcon v-if="item.iconName" :name="item.iconName" />
                                <component :is="item.icon" v-else />
                                <span class="flex-1 truncate">{{ item.title }}</span>
                                <span v-if="item.subtitle" class="truncate text-xs text-muted-foreground">
                                    {{ item.subtitle }}
                                </span>
                                <Kbd v-if="item.scope" :title="t('Search in {label}', { label: item.scope.label })">Tab</Kbd>
                                <CommandShortcut v-if="item.shortcut">{{ formatShortcut(item.shortcut) }}</CommandShortcut>
                            </CommandItem>
                        </CommandGroup>
                    </template>
                </CommandList>

                <div class="flex items-center justify-between gap-4 border-t px-3 py-2 text-xs text-muted-foreground">
                    <div class="flex items-center gap-3">
                        <span class="flex items-center gap-1">
                            <Kbd>↑↓</Kbd> {{ t('Navigate') }}
                        </span>
                        <span class="flex items-center gap-1">
                            <Kbd>↵</Kbd> {{ t('Select') }}
                        </span>
                    </div>
                    <Button v-if="search.trim().length >= 2 && !scope" variant="link" size="xs" class="h-auto p-0 text-foreground"
                        @click="navigateTo(`/grunt/search?q=${encodeURIComponent(search)}`)">
                        {{ t('All results →') }}
                    </Button>
                    <Kbd v-else>Esc</Kbd>
                </div>
            </Command>
        </DialogContent>
    </Dialog>
</template>
