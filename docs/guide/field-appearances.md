# Field appearances

The same value can be drawn in different ways: a Select as radio buttons, a
Rating as smileys. The field type keeps deciding what is stored, validated and
filtered; the *appearance* only decides which component draws it.

## Choosing one

In the DocType designer: **Display → Appearance**. The list has what fits the
field's type.

| Field type | Appearances |
|---|---|
| Select | `radio`, `buttons` |
| Check | `switch`, `yes_no` |
| Rating | `numbers`, `smileys` |
| Int, Float, Percent | `slider` - needs `min_value` and `max_value` |

In JSON it is one property, and without it nothing changes:

```json
{ "fieldname": "priority", "fieldtype": "Select", "options": "Low\nHigh", "appearance": "buttons" }
```

Another app can set it through `properties` in its `doctype_ext/`, and a form
script through `frm.set_df_property('priority', 'appearance', 'radio')`.

A Check stores an empty value as "no", so `yes_no` can't show "not answered
yet". Use a Select for that.

## Adding one from an app

A folder is enough, nothing has to be registered:

```
apps/demo/field_appearances/traffic_light/
    manifest.json
    Field.vue
    ListCell.vue    optional
```

It is stored as `demo/traffic_light`. Rebuild the frontend after adding it.

The app needs a `tsconfig.json` at its root that maps `@/*` to
`../grunt/frontend/src/*`: Vue reads the types of `defineProps` through it, and
without it the build stops at `Failed to resolve import source "@/types"`.

`manifest.json`:

```json
{ "label": "Traffic light", "icon": "circle", "types": ["Rating"] }
```

| Key | Meaning |
|---|---|
| `label` | Name in the designer, in English; it goes into the app's translation catalog |
| `icon` | Lucide icon name |
| `types` | Field types it can draw |
| `requires` | Field properties it can't work without, e.g. `["min_value", "max_value"]` |
| `own_label` | It draws the field's label itself |
| `table_inline` | Compact enough for a cell of a child table; otherwise cells keep the default |

`Field.vue`:

```vue
<script setup lang="ts">
import type { BaseFieldProps } from '@/types'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'

const props = defineProps<BaseFieldProps>()
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const COLORS = ['bg-red-500', 'bg-yellow-500', 'bg-green-500']

function choose(step: unknown) {
  if (step) emit('update:modelValue', Number(step))
  else if (!props.field.required) emit('update:modelValue', null)
}
</script>

<template>
  <ToggleGroup
    type="single"
    variant="outline"
    :model-value="String(modelValue ?? '')"
    :disabled="disabled || field.read_only"
    :aria-label="field.label"
    :aria-invalid="error ? true : undefined"
    @update:model-value="choose"
  >
    <ToggleGroupItem v-for="(color, i) in COLORS" :key="color" :value="String(i + 1)" :aria-label="String(i + 1)">
      <span :class="['size-4 rounded-full', color]" />
    </ToggleGroupItem>
    <!-- A longer scale: the value has no light of its own -->
    <span v-if="Number(modelValue) > COLORS.length" class="ml-2">{{ modelValue }}</span>
  </ToggleGroup>
</template>
```

`ListCell.vue` gets `value`, `row`, `field` and `statusConfig`, like a field
type's own. Without it lists show the type's cell.

Rules for the component:

- build it from the shadcn-vue components in `@/components/ui`;
- emit the values the type's own component emits, and nothing on mount;
- respect `disabled`, `field.read_only` and `error`, work from the keyboard;
- let an optional field be cleared, and keep a required one filled;
- show a stored value it has no control for instead of replacing it. For a
  Select, `useSelectField` returns `optionsWithCurrent` for that.

## When it doesn't fit

If the app is gone, the type isn't supported or a required property is empty,
the form uses the type's own component and warns in the browser console. The
designer shows the stored name as "not available".

Filters, bulk edit, editing in the report grid, print and export always use the type itself.
