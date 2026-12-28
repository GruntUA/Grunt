import { onBeforeUnmount, onMounted, shallowRef } from 'vue'

import type { ActionRegistry } from '@/core/actions'
import type { FormProxy } from '@/core/scripting/executor'

export interface ActiveForm {
  doctype: string
  /** `null` - a new document. */
  id: string | null
  actions: ActionRegistry<FormProxy>
}

/** The document form on the screen - the command palette offers its actions. */
export const activeForm = shallowRef<ActiveForm | null>(null)

export function useActiveForm(form: ActiveForm): void {
  onMounted(() => { activeForm.value = form })
  onBeforeUnmount(() => {
    // The next form may be mounted before this one goes.
    if (activeForm.value === form) activeForm.value = null
  })
}
