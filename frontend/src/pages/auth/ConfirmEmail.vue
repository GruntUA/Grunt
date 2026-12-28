<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { ref, onMounted } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { authApi } from '@/core/api/auth-admin'
import AppBrand from '@/components/app/AppBrand.vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Spinner } from '@/components/ui/spinner'

// The link from the "confirm your new email" letter: works without signing in -
// it may be opened on another device than the one that asked for the change.
const { t } = useI18n()
const router = useRouter()
const route = useRoute()

const loading = ref(true)
const email = ref('')
const error = ref('')

onMounted(async () => {
  const token = (route.query.token as string) ?? ''
  if (!token) {
    error.value = t('The link is invalid or has already been used')
    loading.value = false
    return
  }
  try {
    email.value = (await authApi.confirmEmailChange(token)).email
  } catch (e: any) {
    const body = e?.response?.data
    const detail = body?.error?.message ?? body?.detail
    error.value = typeof detail === 'string' ? detail : e?.message || t('Something went wrong')
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div class="bg-muted flex h-dvh flex-col items-center justify-center-safe gap-6 overflow-y-auto p-6 md:p-10">
    <div class="flex w-full max-w-sm flex-col gap-6">
      <AppBrand class="self-center" />

      <Card>
        <CardHeader class="text-center">
          <CardTitle class="text-xl">{{ t('Confirm email') }}</CardTitle>
          <CardDescription v-if="email">
            {{ t('Your account email is now {email}.', { email }) }}
          </CardDescription>
        </CardHeader>
        <CardContent class="flex flex-col gap-4">
          <div v-if="loading" class="flex justify-center"><Spinner /></div>
          <Alert v-else-if="error" variant="destructive">
            <AlertDescription>{{ error }}</AlertDescription>
          </Alert>
          <Button v-if="!loading" class="w-full" @click="router.push('/login')">{{ t('Go to sign in') }}</Button>
        </CardContent>
      </Card>
    </div>
  </div>
</template>
