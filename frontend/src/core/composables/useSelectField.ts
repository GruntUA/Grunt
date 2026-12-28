import { computed, inject, shallowRef, watchEffect, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import type { BaseFieldProps } from '@/types'
import { fieldSelectOptions, resolveOptionIcons } from '@/lib/selectOptions'
import { STATUS_CONFIG, statusToneClass } from '@/core/status'

export interface SelectFieldOption {
  value: string
  label: string
  icon: Component | null
  /** Badge classes on the status field of the DocType, null on any other. */
  tone: string | null
}

/** What every look of a Select needs: its options with captions, icons and colours, and its state. */
export function useSelectField(props: BaseFieldProps) {
  const { locale } = useI18n()

  const parsedOptions = computed(() => fieldSelectOptions(props.field, locale.value))

  // Lazily resolve icon names -> components, keyed by name.
  const iconMap = shallowRef<Record<string, Component>>({})
  watchEffect(async () => {
    iconMap.value = await resolveOptionIcons(parsedOptions.value)
  })

  // On the status field of the surrounding DocType options render as the same
  // coloured badges as in lists.
  const statusConfig = inject(STATUS_CONFIG, null)
  const indicators = computed(() =>
    statusConfig?.value?.field === props.field.fieldname ? statusConfig.value.indicators : null,
  )

  const options = computed<SelectFieldOption[]>(() =>
    parsedOptions.value.map((o) => {
      const ind = indicators.value?.find((i) => i.value === o.value)
      return {
        value: o.value,
        label: ind?.label || o.label,
        icon: o.icon ? (iconMap.value[o.icon] ?? null) : null,
        tone: indicators.value ? statusToneClass(ind?.color) : null,
      }
    }),
  )

  const current = computed(() => {
    const v = props.modelValue
    return v == null || v === '' ? undefined : String(v)
  })

  /** `options`, and the stored value when it is no longer one of them. */
  const optionsWithCurrent = computed<SelectFieldOption[]>(() => {
    const value = current.value
    if (value === undefined || options.value.some((o) => o.value === value)) return options.value
    return [...options.value, { value, label: props.field.option_labels?.[value] ?? value, icon: null, tone: null }]
  })

  const readonly = computed(() => !!props.disabled || !!props.field.read_only)

  // Optional fields get a clear affordance - neither a Select nor radio
  // buttons can be deselected by themselves.
  const clearable = computed(() => !readonly.value && !props.field.required && current.value != null)

  return { options, optionsWithCurrent, current, readonly, clearable }
}
