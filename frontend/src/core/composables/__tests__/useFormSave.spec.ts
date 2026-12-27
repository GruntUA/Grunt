import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('@/core/scripting/executor', () => ({ clearScriptCache: vi.fn() }))
vi.mock('@/stores/app', () => ({ useAppStore: () => ({ markStale: vi.fn() }) }))

import { useFormSave } from '../useFormSave'
import { useDialog } from '../useDialog'

beforeEach(() => setActivePinia(createPinia()))

function rejectWith(status: number, code: string) {
  return Object.assign(new Error('save failed'), {
    response: { status, data: { error: { code, message: 'server says no' } } },
  })
}

function setup(error: unknown, overrides: Partial<Parameters<typeof useFormSave>[0]> = {}) {
  const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn() }
  const queryClient = { invalidateQueries: vi.fn() }
  const reload = vi.fn(async () => {})
  const { handleSave } = useFormSave({
    doctype: 'Role',
    id: 'Clerk',
    dt: ref(null),
    form: ref({ name: 'Clerk' }),
    validationErrors: ref({}),
    save: () => Promise.reject(error),
    reload,
    runScriptEvent: async () => true,
    validateForm: () => true,
    focusFirstError: vi.fn(),
    markAllowLeave: vi.fn(),
    finishLinkCreate: () => false,
    queryClient: queryClient as never,
    dtStore: { invalidate: vi.fn() },
    router: {} as never,
    toast,
    ...overrides,
  })
  return { handleSave, toast, reload }
}

describe('form save conflicts', () => {
  it('a stale document (someone saved it meanwhile) offers a reload', async () => {
    const { handleSave, toast, reload } = setup(rejectWith(409, 'STALE_DOCUMENT'))
    await handleSave()

    expect(toast.error).not.toHaveBeenCalled()
    expect(toast.warning).toHaveBeenCalledOnce()
    const [message, , opts] = toast.warning.mock.calls[0]
    expect(message).toBe('server says no')
    expect(opts.duration).toBe(Infinity)

    opts.action.onClick()
    expect(reload).toHaveBeenCalledOnce()
  })

  it('any other conflict (a duplicate value) is a plain error', async () => {
    const { handleSave, toast } = setup(rejectWith(409, 'HTTP_409'))
    await handleSave()

    expect(toast.warning).not.toHaveBeenCalled()
    expect(toast.error).toHaveBeenCalledWith('server says no')
  })
})

describe('form save over duplicate data', () => {
  it('a DocType save refused by DUPLICATE_DATA lists the records of the DocType edited', async () => {
    const detail = { columns: ['employee', 'year'], duplicates: [{ value: ['A', 2026], ids: ['a1', 'a2'] }] }
    const error = Object.assign(new Error('save failed'), {
      response: { status: 409, data: { error: { code: 'DUPLICATE_DATA', message: 'dup', details: [detail] } } },
    })
    const form = ref({
      name: 'Allocation',
      fields: [{ fieldname: 'employee', label: 'Employee', fieldtype: 'Data' }],
    })
    const { handleSave, toast } = setup(error, { doctype: 'DocType', id: 'Allocation', form })
    await handleSave()

    expect(toast.error).not.toHaveBeenCalled()
    const { state } = useDialog()
    expect(state.type).toBe('component')
    expect(state.componentProps).toMatchObject({
      doctype: 'Allocation',
      data: detail,
      labels: { employee: 'Employee' },
      linkable: true,
    })
    useDialog().close()
  })
})

describe('form save in maintenance mode', () => {
  it('handleSave blocked keeps draft', async () => {
    const { useMaintenanceStore } = await import('@/stores/maintenance')
    const store = useMaintenanceStore()
    store.markActive('Оновлення')
    vi.spyOn(store, 'refresh').mockResolvedValue()

    const save = vi.fn()
    const form = ref({ name: 'Clerk', description: 'unsaved edit' })
    const toast = { success: vi.fn(), error: vi.fn(), warning: vi.fn() }
    const { handleSave } = useFormSave({
      doctype: 'Role',
      id: 'Clerk',
      dt: ref(null),
      form,
      validationErrors: ref({}),
      save,
      reload: vi.fn(),
      runScriptEvent: async () => true,
      validateForm: () => true,
      focusFirstError: vi.fn(),
      markAllowLeave: vi.fn(),
      finishLinkCreate: () => false,
      queryClient: { invalidateQueries: vi.fn() } as never,
      dtStore: { invalidate: vi.fn() },
      router: {} as never,
      toast,
    })

    await handleSave()

    expect(save).not.toHaveBeenCalled()
    expect(toast.warning).toHaveBeenCalledOnce()
    expect(toast.error).not.toHaveBeenCalled()
    expect(form.value.description).toBe('unsaved edit')
  })

  it('a refused save (503 MAINTENANCE) adds no error of its own', async () => {
    const { handleSave, toast } = setup(rejectWith(503, 'MAINTENANCE'))
    await handleSave()

    expect(toast.error).not.toHaveBeenCalled()
  })
})
