<script setup lang="ts">
import { formatValue } from '@/core/formatValue'
import { useI18n } from 'vue-i18n'
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { reportsApi } from '@/core/api/reports'
import { addUrlFilters, periodRange } from './drilldown'
import { metaApi } from '@/core/api/meta'
import { useDocTypeAllows } from '@/core/composables/useDocTypeAllows'
import type { DocField, ListFilter, PreparedState, ReportChartConfig } from '@/types'
import { Download, RefreshCw, Settings2, FileBarChart2, FileX, ImageDown, Play, CircleAlert, Clock } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Spinner } from '@/components/ui/spinner'
import { useNotifications } from '@/core/composables/useNotifications'
import { formatDateTime } from '@/core/datetime'
import { Empty, EmptyHeader, EmptyMedia, EmptyTitle } from '@/components/ui/empty'
import { Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import FilterBar from '@/components/views/FilterBar.vue'
import ReportChart from '@/components/reports/ReportChart.vue'
import { setPageTitle } from '@/core/composables/usePageTitle'
import { appUrl } from '@/core/workspaceUrl'
import { conditionsOf } from '@/core/filterGroups'
import { filterKey } from '@/core/filterOps'

const { t } = useI18n()

const props = defineProps<{
    workspaceName: string
    reportName: string
}>()

// The builder saves a Report - its rules decide.
const canBuild = useDocTypeAllows('Report', 'write')
const router = useRouter()

const report = ref<any>(null)
const data = ref<any[]>([])
const columns = ref<any[]>([])
const loading = ref(false)
const meta = ref<any>(null)
const filters = ref<Record<string, any>>({})
const filterFields = ref<DocField[]>([])
let filterFieldsLoaded = false

// Prepared report: the result comes from a background run - its state here.
const prepared = ref<PreparedState | null>(null)
const preparing = ref(false)
const isPrepared = computed(() => !!report.value?.prepared_report)
const pending = computed(() => prepared.value?.status === 'Queued' || prepared.value?.status === 'Started')

// Each request for the report's state takes a number; a response that is no
// longer the latest (the filters or the report changed meanwhile) is dropped.
let generation = 0

async function prepare() {
    const mine = ++generation
    preparing.value = true
    try {
        const state = await reportsApi.prepare(props.reportName, filters.value)
        if (mine === generation) prepared.value = state
    } finally {
        preparing.value = false
    }
}

// The worker pings the user when their run is done (or failed).
const { onUserEvent, offUserEvent } = useNotifications()
function onPrepared(d: Record<string, unknown>) {
    if (d.report === props.reportName) fetchReport()
}
onUserEvent('prepared_report', onPrepared)
onUnmounted(() => offUserEvent('prepared_report', onPrepared))

const chartConfig = computed<ReportChartConfig | null>(() => {
    const c = report.value?.chart_config
    return c && c.type && c.label_field ? c as ReportChartConfig : null
})
const viewMode = ref<'table' | 'chart' | 'both'>('table')
watch(chartConfig, (c) => { viewMode.value = c ? 'both' : 'table' })

const chartRef = ref<InstanceType<typeof ReportChart> | null>(null)
async function exportChartPng() {
    const url = await chartRef.value?.toPng()
    if (!url) return
    const a = document.createElement('a')
    a.href = url
    a.download = `${report.value?.report_name || 'report'}.png`
    a.click()
}

async function loadFilterFields() {
    filterFieldsLoaded = true
    const cfg = report.value?.filters_config
    const doctype = report.value?.ref_doctype
    if (!Array.isArray(cfg) || cfg.length === 0 || !doctype) {
        filterFields.value = []
        return
    }
    try {
        const dt = await metaApi.get(doctype)
        const wanted = new Set(cfg.map((c: any) => c.fieldname))
        filterFields.value = (dt.fields ?? [])
            .filter((f) => wanted.has(f.fieldname))
            .map((f) => ({ ...f, in_filter: true }))
    } catch {
        filterFields.value = []
    }
}

function onFiltersChange(active: ListFilter[]) {
    const next: Record<string, any> = {}
    for (const f of conditionsOf(active)) {
        if (f.value === '' || f.value == null) continue
        next[filterKey(f.fieldname, f.op)] = f.value
    }
    filters.value = next
    fetchReport()
}

async function fetchReport() {
    const mine = ++generation
    loading.value = true
    try {
        // 1. Fetch metadata
        report.value = await reportsApi.get(props.reportName)
        setPageTitle(report.value?.report_name || props.reportName)
        if (!filterFieldsLoaded) await loadFilterFields()

        // 2. Run report
        const runRes = await reportsApi.run(props.reportName, filters.value)
        if (mine !== generation) return
        data.value = runRes.data
        columns.value = runRes.columns
        meta.value = runRes.meta
        prepared.value = runRes.prepared ?? null
    } finally {
        if (mine === generation) loading.value = false
    }
}

onMounted(fetchReport)
watch(() => props.reportName, () => {
    filterFieldsLoaded = false
    filters.value = {}
    fetchReport()
})

/** Sum of every column flagged with `total: true`; null when none apply. */
const totalsRow = computed<Record<string, number> | null>(() => {
    const totalCols = columns.value.filter((c) => c.total)
    if (totalCols.length === 0 || data.value.length === 0) return null
    const acc: Record<string, number> = {}
    for (const col of totalCols) {
        acc[col.fieldname] = data.value.reduce((s, r) => s + (Number(r[col.fieldname]) || 0), 0)
    }
    return acc
})

function formatCell(val: unknown, fieldtype: string, options?: string): string {
    return formatValue({ fieldtype, options }, val)
}

/**
 * Aggregated List reports: each row summarises the documents sharing its
 * group values (`meta.drilldown`). A date group opens its whole period; rows
 * whose group value is empty can't be expressed as a filter, so they stay plain.
 */
function drilldownQuery(row: Record<string, any>): Record<string, string> | null {
    const dd = meta.value?.drilldown
    if (!dd) return null
    const query: Record<string, string> = {}
    addUrlFilters(query, filters.value)
    addUrlFilters(query, dd.conditions ?? {})
    for (const field of dd.group_by as string[]) {
        const value = row[field]
        if (value === null || value === undefined || value === '') return null
        const bucket = dd.date_groups?.[field]
        if (bucket) {
            const range = periodRange(bucket, String(value))
            if (!range) return null
            query[`filter[${field}__gte]`] = range[0]
            query[`filter[${field}__lt]`] = range[1]
        } else {
            query[`filter[${field}__eq]`] = String(value)
        }
    }
    return query
}

function openDrilldown(row: Record<string, any>) {
    const query = drilldownQuery(row)
    if (!query) return
    router.push(appUrl({ name: meta.value.drilldown.doctype, workspace: props.workspaceName, query }))
}

function openBuilder() {
    router.push({ name: 'report-builder', params: { workspaceName: props.workspaceName, reportName: props.reportName } })
}
</script>

<template>
    <div class="flex flex-col gap-6 p-8">
        <!-- Header -->
        <div class="flex items-end justify-between gap-4">
            <div>
                <h2 class="text-2xl font-semibold tracking-tight text-foreground flex items-center gap-2">
                    <FileBarChart2 class="size-6 text-primary" />
                    {{ report?.report_name || reportName }}
                </h2>
                <div class="flex items-center gap-2 mt-1">
                    <Badge variant="secondary" class="font-normal">{{ report?.report_type }}</Badge>
                    <p class="text-muted-foreground" v-if="meta">
                        {{ t('{n} records', { n: String(meta.rows) }) }} • {{ meta.time_ms }} {{ t('ms') }}
                    </p>
                </div>
            </div>
            
            <div class="flex items-center gap-2">
                <ToggleGroup v-if="chartConfig" type="single" variant="outline" size="sm" class="mr-1"
                    :model-value="viewMode" @update:model-value="(v) => v && (viewMode = v as typeof viewMode)">
                    <ToggleGroupItem
                        v-for="m in ([['table', t('Table')], ['chart', t('Chart')], ['both', t('Both')]] as const)"
                        :key="m[0]" :value="m[0]">
                        {{ m[1] }}
                    </ToggleGroupItem>
                </ToggleGroup>
                <Button v-if="chartConfig && viewMode !== 'table'" variant="outline" size="sm" @click="exportChartPng">
                    <ImageDown />
                    PNG
                </Button>
                <Button variant="outline" size="sm" @click="fetchReport" :disabled="loading">
                    <RefreshCw :class="{ 'animate-spin': loading }" />
                    {{ t('Refresh') }}
                </Button>
                <Button v-if="!isPrepared || prepared?.status === 'Completed'" variant="outline" size="sm" as="a"
                    :href="reportsApi.exportXlsxUrl(reportName, filters)" download>
                    <Download class="size-4 mr-2" />
                    XLSX
                </Button>
                <Button size="sm" @click="openBuilder" v-if="canBuild">
                    <Settings2 class="size-4 mr-2" />
                    {{ t('Builder') }}
                </Button>
            </div>
        </div>

        <!-- Filters -->
        <div v-if="filterFields.length" class="p-3 rounded-lg border bg-card/50">
            <FilterBar
                :fields="filterFields"
                :doctype="report?.ref_doctype || undefined"
                @change="onFiltersChange"
            />
        </div>

        <!-- Prepared report: the state of its last background run -->
        <Alert v-if="isPrepared && prepared" :variant="prepared.status === 'Error' ? 'destructive' : 'default'">
            <Spinner v-if="pending" />
            <CircleAlert v-else-if="prepared.status === 'Error'" />
            <Clock v-else />
            <AlertTitle>
                <template v-if="pending">{{ t('The report is being calculated…') }}</template>
                <template v-else-if="prepared.status === 'Completed'">
                    {{ t('Calculated {date}', { date: formatDateTime(prepared.finished_at) }) }}
                </template>
                <template v-else-if="prepared.status === 'Error'">{{ t('The calculation failed') }}</template>
                <template v-else>{{ t('Not calculated for these filters yet') }}</template>
            </AlertTitle>
            <AlertDescription class="flex flex-wrap items-center justify-between gap-2">
                <span v-if="prepared.status === 'Error'" class="whitespace-pre-wrap">{{ prepared.error }}</span>
                <span v-else-if="pending">{{ t('It runs in the background - you can leave the page; the result will appear here.') }}</span>
                <span v-else>{{ t('A heavy report is calculated in the background and saved.') }}</span>
                <Button v-if="!pending" size="sm" :disabled="preparing" @click="prepare">
                    <Play />
                    {{ prepared.status ? t('Recalculate') : t('Calculate') }}
                </Button>
            </AlertDescription>
        </Alert>

        <!-- Chart -->
        <div v-if="chartConfig && viewMode !== 'table'" class="border rounded-lg shadow-sm bg-card p-4">
            <ReportChart v-if="data.length" ref="chartRef" :config="chartConfig" :columns="columns" :data="data" />
            <div v-else class="h-[360px] flex items-center justify-center text-muted-foreground">
                {{ t('No data') }}
            </div>
        </div>

        <!-- Table -->
        <div v-show="viewMode !== 'chart'" class="rounded-lg border bg-card">
            <Table>
                <TableHeader>
                    <TableRow>
                        <TableHead v-for="col in columns" :key="col.fieldname">{{ col.label }}</TableHead>
                    </TableRow>
                </TableHeader>
                <TableBody>
                    <template v-if="loading && data.length === 0">
                        <TableRow v-for="i in 5" :key="i">
                            <TableCell v-for="col in columns.length || 5" :key="col">
                                <Skeleton class="h-4 w-full" />
                            </TableCell>
                        </TableRow>
                    </template>
                    <TableRow v-else-if="data.length === 0" class="hover:bg-transparent">
                        <TableCell :colspan="columns.length">
                            <Empty>
                                <EmptyHeader>
                                    <EmptyMedia variant="icon"><FileX /></EmptyMedia>
                                    <EmptyTitle>{{ t('No data') }}</EmptyTitle>
                                </EmptyHeader>
                            </Empty>
                        </TableCell>
                    </TableRow>
                    <template v-else>
                        <TableRow v-for="(row, ri) in data" :key="ri"
                            :class="{ 'cursor-pointer': drilldownQuery(row) }"
                            :title="drilldownQuery(row) ? t('Open documents') : undefined"
                            @click="openDrilldown(row)">
                            <TableCell v-for="col in columns" :key="col.fieldname">
                                {{ formatCell(row[col.fieldname], col.fieldtype, col.options) }}
                            </TableCell>
                        </TableRow>
                    </template>
                </TableBody>
                <TableFooter v-if="totalsRow && data.length">
                    <TableRow>
                        <TableCell v-for="(col, ci) in columns" :key="col.fieldname">
                            <template v-if="totalsRow?.[col.fieldname] !== undefined">
                                {{ formatCell(totalsRow?.[col.fieldname], col.fieldtype, col.options) }}
                            </template>
                            <template v-else-if="ci === 0">{{ t('Total') }}</template>
                        </TableCell>
                    </TableRow>
                </TableFooter>
            </Table>
        </div>
    </div>
</template>
