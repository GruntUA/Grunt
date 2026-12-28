<script setup lang="ts">
import { onBeforeUnmount, useTemplateRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Alert, AlertDescription } from '@/components/ui/alert'
import type { Captcha } from '@/core/captcha'
import { loadCaptchaModule } from '@/core/captchaModule'

const props = defineProps<{ captcha: Captcha }>()

const { t, locale } = useI18n()
const box = useTemplateRef<HTMLElement>('box')
// One widget per component: the parent keys it by place.
const { visible, widget, handle } = props.captcha
let gone = false
const LOAD_TIMEOUT = 12_000

watch(
  box,
  async (element) => {
    if (!element || !widget.value) return
    const { module, options } = widget.value
    // A blocked host may neither answer nor refuse.
    const timer = setTimeout(() => { if (!gone) handle.value ??= 'failed' }, LOAD_TIMEOUT)
    try {
      if (!module) throw new Error('the provider is not available')
      const provider = await loadCaptchaModule(module)
      const mounted = await provider.mount(element, { ...options, lang: locale.value })
      if (gone || handle.value) mounted.destroy()
      else handle.value = mounted
    } catch {
      if (!gone) handle.value = 'failed'
    } finally {
      clearTimeout(timer)
    }
  },
  { immediate: true, flush: 'post' },
)

onBeforeUnmount(() => {
  gone = true
  if (handle.value && handle.value !== 'failed') handle.value.destroy()
  handle.value = null
})
</script>

<template>
  <div v-if="visible" :data-captcha-place="captcha.place">
    <div ref="box" />
    <Alert v-if="handle === 'failed'" variant="destructive">
      <AlertDescription>{{ t('The robot check could not be loaded. Reload the page.') }}</AlertDescription>
    </Alert>
  </div>
</template>
