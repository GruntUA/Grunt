import { call } from '@/core/api/call'
import client from './client'

export interface AppPage {
  name: string
  route: string
  title?: string | null
  icon?: string | null
  component?: string | null
  app?: string | null
  sidebar_section?: string | null
  sidebar_order?: number | null
  is_default_home?: boolean
}

export async function fetchPages(): Promise<AppPage[]> {
  const r = await call('grunt.api.v1.pages.list_pages')
  return r ?? []
}

/** Compute widget data for a Page by name. */
export async function getPageData(
  name: string,
  opts?: { dateFrom?: string; dateTo?: string },
): Promise<Record<string, unknown>> {
  const params: Record<string, string> = {}
  if (opts?.dateFrom) params.date_from = opts.dateFrom
  if (opts?.dateTo)   params.date_to   = opts.dateTo
  const r = await client.get(`/api/v1/page-data/${encodeURIComponent(name)}`, { params })
  return r.data.data
}

/** Recompute one widget of a Page for another period (the widget's period switcher). */
export async function getPageWidgetData(
  name: string,
  widget: string,
  period: string,
  opts?: { dateFrom?: string; dateTo?: string },
): Promise<unknown> {
  const params: Record<string, string> = { period }
  if (opts?.dateFrom) params.date_from = opts.dateFrom
  if (opts?.dateTo)   params.date_to   = opts.dateTo
  const r = await client.get(`/api/v1/page-data/${encodeURIComponent(name)}/${encodeURIComponent(widget)}`, { params })
  return r.data.data
}
