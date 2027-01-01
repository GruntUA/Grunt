<script setup lang="ts">
/** The body of the delete dialogs (form and list): what links to the documents,
 * what happens to each link, and the choices - see useDeleteImpact. */
import { computed, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import LinkField from '@/components/fields/Link/Link.vue'
import type { DeleteImpactGroup, DeletePolicy } from '@/core/api/docs'
import type { DeleteImpactState } from '@/core/composables/useDeleteImpact'
import type { DocField } from '@/types'

const props = defineProps<{ state: DeleteImpactState }>()

const { t } = useI18n()
const id = useId()

// The refs of the composable, unwrapped for the template.
const {
  impact, groups, loading, failed, replaceWith, linkActions, acknowledged,
  hasRefs, replaceIsSelf, canReassign, needsAck,
} = props.state

const replaceField = computed(() => ({
  fieldname: 'replace_with',
  fieldtype: 'Link',
  label: '',
  options: props.state.doctype.value,
} as DocField))

const consequences = computed<Partial<Record<DeletePolicy, string>>>(() => ({
  restrict: t('Blocks deletion'),
  cascade: t('Will be deleted'),
  clear: t('Will be emptied'),
  keep: t('Link will become invalid'),
}))
const choices = computed<Partial<Record<DeletePolicy, string>>>(() => ({
  clear: t('Empty the field'),
  cascade: t('Delete these documents'),
  keep: t('Leave as is'),
}))

/** In a child table the cascade takes the row, not the document. */
function choiceLabel(g: DeleteImpactGroup, choice: DeletePolicy): string {
  return choice === 'cascade' && g.in_child ? t('Delete these rows') : (choices.value[choice] ?? choice)
}

function groupLine(g: DeleteImpactGroup): string {
  const parts = [g.label]
  if (g.field_label) parts.push(g.field_label)
  if (g.in_child && g.parent_doctype) parts.push(t('in {doctype}', { doctype: g.parent_doctype }))
  return parts.join(' · ')
}
</script>

<template>
  <div v-if="loading && !impact" class="flex items-center gap-2 text-muted-foreground">
    <Spinner /> {{ t('Checking links…') }}
  </div>

  <Alert v-else-if="failed" variant="destructive">
    <AlertDescription>
      {{ t('Could not check what links here.') }}
      <Button variant="outline" size="sm" @click="state.load()">{{ t('Retry') }}</Button>
    </AlertDescription>
  </Alert>

  <div v-else-if="hasRefs" class="grid gap-4">
    <p class="text-muted-foreground">
      {{ t('Other documents link here') }}
      (<span class="font-medium text-foreground">{{ impact!.total }}</span>).
    </p>

    <ul class="max-h-60 overflow-y-auto rounded-md border divide-y">
      <li v-for="g in groups" :key="g.key ?? ''" class="grid gap-1.5 px-3 py-2">
        <div class="flex items-center justify-between gap-3">
          <span class="truncate">{{ groupLine(g) }}</span>
          <span class="shrink-0 tabular-nums text-muted-foreground">{{ g.count }}</span>
        </div>
        <template v-if="!canReassign">
          <Select
            v-if="g.key && g.choices.length"
            :model-value="linkActions[g.key]"
            @update:model-value="state.choose(g.key, String($event))"
          >
            <SelectTrigger class="w-full" :aria-label="groupLine(g)">
              <SelectValue :placeholder="t('Choose what to do…')" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem v-for="choice in g.choices" :key="choice" :value="choice">{{ choiceLabel(g, choice) }}</SelectItem>
            </SelectContent>
          </Select>
          <Badge v-else-if="g.policy !== 'ask'" :variant="g.policy === 'restrict' ? 'destructive' : 'secondary'">
            {{ consequences[g.policy] }}
          </Badge>
        </template>
      </li>
    </ul>

    <Field :data-invalid="replaceIsSelf || undefined">
      <FieldLabel>{{ t('Replace with') }}</FieldLabel>
      <LinkField
        :field="replaceField"
        :model-value="replaceWith"
        @update:model-value="replaceWith = ($event as string) ?? ''"
      />
      <FieldError v-if="replaceIsSelf">{{ t('Cannot replace with the document being deleted.') }}</FieldError>
    </Field>

    <Field v-if="needsAck && !impact!.blocked && !canReassign" orientation="horizontal">
      <Checkbox
        :id="`${id}-ack`"
        :model-value="acknowledged"
        :disabled="loading"
        @update:model-value="acknowledged = $event === true"
      />
      <FieldLabel :for="`${id}-ack`" class="font-normal text-muted-foreground">
        {{ t('I understand what happens to the linked documents') }}
      </FieldLabel>
    </Field>
  </div>

  <slot v-else />
</template>
