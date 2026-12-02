import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }), useRoute: () => ({ params: {} }) }))

const list = vi.fn()
vi.mock('@/core/api/docs', () => ({ docsApi: { list: (...a: unknown[]) => list(...a), update: vi.fn() } }))

const auth = { user: { id: 'u@example.com', email: 'u@example.com', roles: ['HR User'] } }
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const getMeta = vi.fn()
vi.mock('@/core/api/meta', () => ({ metaApi: { get: (...a: unknown[]) => getMeta(...a) } }))

import CalendarView from '../CalendarView.vue'
import { i18n } from '@/plugins/i18n'
import type { DocType } from '@/types'

let w: VueWrapper | undefined
afterEach(() => { w?.unmount(); list.mockReset(); vi.useRealTimers() })
beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 10, 18)) // листопад 2026: сітка 2026-10-26 … 2026-12-06
})

function dt(extra: Partial<DocType> = {}): DocType {
  return { name: 'Absence', fields: [], title_field: 'employee', ...extra } as DocType
}

async function mountView(doctype: DocType, props: Record<string, unknown> = {}) {
  list.mockResolvedValue({ data: [] })
  w = mount(CalendarView, {
    props: { doctype, dateField: 'from_date', ...props },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  return w
}

describe('CalendarView fetch window', () => {
  it('asks only for documents that overlap the visible grid', async () => {
    await mountView(dt())
    expect(list).toHaveBeenCalledTimes(1)
    const [, params] = list.mock.calls[0]
    expect(params.rawFilters).toEqual({ from_date__lte: '2026-12-06', from_date__gte: '2026-10-26' })
  })

  it('with an end field: spans ending in the grid, plus one-day documents without an end', async () => {
    await mountView(dt({ calendar_end_date_field: 'to_date', calendar_title_field: 'employee_name' }))
    expect(list).toHaveBeenCalledTimes(2)
    const windows = list.mock.calls.map(([, p]) => p.rawFilters)
    expect(windows).toContainEqual({ from_date__lte: '2026-12-06', to_date__gte: '2026-10-26' })
    expect(windows).toContainEqual({
      from_date__lte: '2026-12-06',
      to_date__isnull: '1',
      from_date__gte: '2026-10-26',
    })
    expect(list.mock.calls[0][1].fields.split(',')).toContain('employee_name')
  })

  it('passes the list filters and reloads when they change', async () => {
    const filters = [{ fieldname: 'absence_type', op: '=', value: 'Відпустка' }]
    const view = await mountView(dt(), { activeFilters: filters })
    expect(list.mock.calls[0][1].filters).toEqual(filters)
    await view.setProps({ activeFilters: [] })
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(2)
    expect(list.mock.calls[1][1].filters).toEqual([])
  })
})

describe('CalendarView week start', () => {
  afterEach(() => { i18n.global.locale.value = 'uk' })

  it('starts the week on the language\'s first day', async () => {
    // uk - Monday (the grid above: 2026-10-26 …); en - Sunday: 2026-11-01 … 2026-12-05.
    i18n.global.locale.value = 'en'
    await mountView(dt())
    expect(list.mock.calls[0][1].rawFilters).toEqual({
      from_date__lte: '2026-12-05',
      from_date__gte: '2026-11-01',
    })
  })
})

describe('CalendarView status colours', () => {
  const indicators = [
    { value: 'Відпустка', color: 'success', label: 'Відпустка' },
    { value: 'Лікарняний', color: 'danger', label: 'Лікарняний' },
  ]

  it('colours DocType events by their status indicator', async () => {
    list.mockResolvedValue({
      data: [
        { id: 'a1', name: 'a1', employee: 'Іваненко', from_date: '2026-11-10', absence_type: 'Відпустка' },
        { id: 'a2', name: 'a2', employee: 'Петренко', from_date: '2026-11-11', absence_type: 'Лікарняний' },
        { id: 'a3', name: 'a3', employee: 'Сидоренко', from_date: '2026-11-12', absence_type: 'Інше' },
      ],
    })
    w = mount(CalendarView, {
      props: { doctype: dt({ status_field: 'absence_type', status_indicators: indicators }), dateField: 'from_date' },
      global: { plugins: [i18n] },
    })
    await flushPromises()
    expect(list.mock.calls[0][1].fields.split(',')).toContain('absence_type')
    const dotOf = (title: string) => w!.findAll('[draggable]')
      .find(el => el.text() === title)!.find('span').classes()
    expect(dotOf('Іваненко')).toContain('bg-green-500')
    expect(dotOf('Петренко')).toContain('bg-red-500')
    expect(dotOf('Сидоренко')).toContain('bg-primary')
  })

  it('does not fetch the status field without indicators', async () => {
    await mountView(dt({ status_field: 'absence_type' }))
    expect(list.mock.calls[0][1].fields.split(',')).not.toContain('absence_type')
  })
})

describe('CalendarView drag and drop', () => {
  const write = [{ role: 'HR User', actions: ['read', 'write'] }]
  const fields = [
    { fieldname: 'from_date', fieldtype: 'Date' },
    { fieldname: 'to_date', fieldtype: 'Date' },
  ]
  const rows = [
    { id: 'a1', name: 'a1', employee: 'Іваненко', from_date: '2026-11-10', status: 'Draft' },
    { id: 'a2', name: 'a2', employee: 'Петренко', from_date: '2026-11-11', status: 'Approved' },
  ]

  async function draggable(doctype: DocType) {
    list.mockResolvedValue({ data: rows })
    w = mount(CalendarView, {
      props: { doctype, dateField: 'from_date' },
      global: { plugins: [i18n] },
    })
    await flushPromises()
    return Object.fromEntries(w.findAll('[draggable]').map(el => [el.text(), el.attributes('draggable')]))
  }

  it('lets a user with write move the events', async () => {
    expect(await draggable(dt({ fields, permissions: write } as never)))
      .toEqual({ Іваненко: 'true', Петренко: 'true' })
  })

  it('not without write on the DocType', async () => {
    const perms = [{ role: 'HR User', actions: ['read'] }]
    expect(await draggable(dt({ fields, permissions: perms } as never)))
      .toEqual({ Іваненко: 'false', Петренко: 'false' })
  })

  it('not when the date field is read-only, or read-only for the role', async () => {
    const readOnly = [{ ...fields[0], read_only: true }, fields[1]]
    expect(await draggable(dt({ fields: readOnly, permissions: write } as never)))
      .toEqual({ Іваненко: 'false', Петренко: 'false' })
    w!.unmount()
    const locked = [{ ...write[0], readonly_fields: ['from_date'] }]
    expect(await draggable(dt({ fields, permissions: locked } as never)))
      .toEqual({ Іваненко: 'false', Петренко: 'false' })
  })

  it('not when the end field is read-only', async () => {
    const readOnly = [fields[0], { ...fields[1], read_only: true }]
    const doctype = dt({ fields: readOnly, permissions: write, calendar_end_date_field: 'to_date' } as never)
    expect(Object.values(await draggable(doctype))).not.toContain('true')
  })

  it('per document by read_only_depends_on, fetching the fields it reads', async () => {
    const conditional = [{ ...fields[0], read_only_depends_on: "eval: doc.status == 'Approved'" }, fields[1]]
    expect(await draggable(dt({ fields: conditional, permissions: write } as never)))
      .toEqual({ Іваненко: 'true', Петренко: 'false' })
    expect(list.mock.calls[0][1].fields.split(',')).toContain('status')
  })

  it('reads the bracket form too', async () => {
    const conditional = [{ ...fields[0], read_only_depends_on: `eval: doc["status"] == 'Approved'` }, fields[1]]
    expect(await draggable(dt({ fields: conditional, permissions: write } as never)))
      .toEqual({ Іваненко: 'true', Петренко: 'false' })
    expect(list.mock.calls[0][1].fields.split(',')).toContain('status')
  })

  it('source events by their own DocType; birthdays never', async () => {
    getMeta.mockResolvedValue({ name: 'Task', fields: [{ fieldname: 'due', fieldtype: 'Date' }], permissions: write })
    list.mockImplementation((doctype: string) => Promise.resolve({
      data: doctype === 'Task'
        ? [{ id: 't1', name: 't1', due: '2026-11-12' }]
        : [{ id: 'e1', name: 'e1', birth: '1990-11-13' }],
    }))
    w = mount(CalendarView, {
      props: {
        doctype: dt({
          calendar_sources: [
            { ref_doctype: 'Task', date_field: 'due' },
            { ref_doctype: 'Employee', date_field: 'birth', event_type: 'birthday' },
          ],
        } as never),
        dateField: 'from_date',
      },
      global: { plugins: [i18n] },
    })
    await flushPromises()
    const chips = Object.fromEntries(w.findAll('[draggable]').map(el => [el.text(), el.attributes('draggable')]))
    expect(chips).toEqual({ t1: 'true', '🎂 e1': 'false' })
    expect(getMeta).toHaveBeenCalledTimes(1)
  })
})
