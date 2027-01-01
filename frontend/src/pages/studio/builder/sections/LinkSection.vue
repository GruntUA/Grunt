<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { computed, ref, onMounted, useId } from 'vue'
import { usePropertyEditor } from '@/core/composables/usePropertyEditor'
import { metaApi } from '@/core/api'
import { hasTrait } from '@/core/fieldRegistry'
import type { DocTypeSummary } from '@/types'
import DocTypeCombobox from '@/components/DocTypeCombobox.vue'
import { Separator } from '@/components/ui/separator'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { Field, FieldDescription, FieldGroup, FieldLabel, FieldLegend, FieldSet } from '@/components/ui/field'

const { t } = useI18n()

const { field, updateField } = usePropertyEditor()
const id = useId()
const doctypeList = ref<DocTypeSummary[]>([])

/** No rule: stored as no value at all. */
const KEEP = 'keep'
const multi = computed(() => field.value.fieldtype === 'MultiLink')
/** A DynamicLink has no one DocType to watch, a virtual field stores nothing. */
const canHaveRule = computed(() =>
  !!field.value.options && !field.value.is_virtual && (multi.value || hasTrait(field.value.fieldtype, 'link')))

onMounted(async () => {
  try { doctypeList.value = await metaApi.list() } catch {}
})
</script>

<template>
  <Separator class="!mb-3" />
  <FieldSet class="mb-4">
    <FieldLegend variant="label">{{ t('Linked DocType') }}</FieldLegend>
    <FieldGroup class="gap-3">
      <DocTypeCombobox
        :model-value="field.options ?? ''"
        :options="doctypeList.map(d => d.name)"
        class="w-full"
        @update:model-value="updateField('options', $event)"
      />

      <Field v-if="field.options">
        <FieldLabel :for="`${id}-link-filters`">{{ t('Link Filters') }}</FieldLabel>
        <Textarea
          :id="`${id}-link-filters`"
          :model-value="field.link_filters ?? ''"
          rows="2"
          :placeholder="`{&quot;status&quot;: &quot;Active&quot;} ${t('or')} eval: {&quot;company&quot;: doc.company}`"
          class="font-mono"
          @update:model-value="(v: string | number) => updateField('link_filters', String(v).trim() || null)"
        />
        <FieldDescription>{{ t('JSON object or') }} <code class="bg-muted px-1 rounded">eval: {"field": doc.field}</code></FieldDescription>
      </Field>

      <Field v-if="canHaveRule">
        <FieldLabel :for="`${id}-on-delete`">{{ t('When the linked document is deleted') }}</FieldLabel>
        <Select
          :model-value="field.on_delete || KEEP"
          @update:model-value="updateField('on_delete', $event === KEEP ? null : $event)"
        >
          <SelectTrigger :id="`${id}-on-delete`" class="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem :value="KEEP">{{ t('Keep the link') }}</SelectItem>
            <SelectItem value="restrict">{{ t('Forbid deletion') }}</SelectItem>
            <SelectItem value="clear" :disabled="!!field.required">{{ t('Empty the field') }}</SelectItem>
            <SelectItem v-if="!multi" value="cascade">{{ t('Delete this document too') }}</SelectItem>
            <SelectItem value="ask">{{ t('Ask when deleting') }}</SelectItem>
          </SelectContent>
        </Select>
        <FieldDescription v-if="field.on_delete === 'clear' && field.required">
          {{ t("A required field can't be emptied: choose another rule.") }}
        </FieldDescription>
      </Field>
    </FieldGroup>
  </FieldSet>
</template>
