# Field Appearances (#492) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a DocField chooses which Vue component draws it (`appearance`), from the core's set or an app's own.

**Architecture:** a new registry, `core/fieldAppearances.ts`, discovers `field_appearances/<name>/` folders in the core and in apps. One resolver picks the component for a field and falls back to the type's own. The server only stores the property.

**Tech Stack:** Vue 3, reka-ui / shadcn-vue, Vitest; Python (Pydantic), pytest.

**Spec:** docs/superpowers/specs/2026-12-28-field-appearances-design.md (same text as the issue)

## Global Constraints

- A field without `appearance` looks and behaves exactly as before. No data migration.
- An appearance emits the same values as the type's default component, and supports `disabled`, `field.read_only`, `error`, keyboard and screen readers. An optional field can be cleared, a required one can't.
- Mounting never emits: opening a document must not change it.
- UI strings through `t('English key')`, Ukrainian in `grunt/i18n/locales/uk/LC_MESSAGES/grunt.po`.
- Filters, bulk edit, print, export and public pages don't change, except for the Rating scale (Task 1).
- Run commands from `apps/grunt`. No `git commit` / `push`: each task ends with green checks, the user commits. Don't start or restart `grunt serve`.
- Work on a new branch from the main one after PR #544 is merged; both change the catalog.

## Review Focus

1. A stored value the appearance can't show (removed Select option, Rating 3.5, slider value above `max_value`): stays visible, isn't rewritten. Tasks 5, 6.
2. The app that brought the appearance is removed: the form opens with the default component. Task 2.
3. A required field: clicking the chosen button again must not empty it. Tasks 5, 6.
4. Opening a document and saving without edits: no `update:modelValue` on mount. Tasks 5, 6.
5. The field type changes from Select to Data: `appearance: "radio"` goes away in the same update. Task 4.

## Files

| File | Responsibility |
|---|---|
| `frontend/src/core/fieldAppearances.ts` (new) | registry, discovery, resolver, fallback |
| `frontend/src/core/listCellRegistry.ts` | `resolveListCell(field)` |
| `frontend/src/components/field_appearances/<name>/` (new) | `manifest.json`, `Field.vue`, optional `ListCell.vue` |
| `frontend/src/core/composables/useSelectField.ts` (new) | options, icons, tones, clearing; shared by Select, `radio`, `buttons` |
| `frontend/src/pages/studio/builder/sections/AppearancePicker.vue` (new) | the designer's select |
| `grunt/metadata/field.py`, `first_sync.py` | the property and its sync |
| `grunt/i18n/extract.py` | manifest labels in the catalog |

---

### Task 1: Rating scale follows `max_value`

**Files:** Modify `frontend/src/components/fields/Rating/{format.ts,ListCell.vue}`, `frontend/src/core/formatValue.ts`, `grunt/i18n/values.py`. Test `frontend/src/core/__tests__/formatValue.spec.ts`, `grunt/i18n/tests/test_rating_format.py`.

**Interfaces:** Produces `ratingMax(field): number` in `frontend/src/components/fields/Rating/scale.ts` = `Math.max(1, Math.round(field.max_value ?? 5))`; `ValueFormatter.rating(n: float, out_of: int = 5) -> str`. `FormatField` (TS) also picks `max_value`.

- [ ] **Step 1: Failing tests**

```ts
expect(formatValue({ fieldtype: 'Rating', max_value: 3 }, 2)).toBe('★★☆ 2')
expect(formatValue({ fieldtype: 'Rating', max_value: 10 }, 7)).toBe('★★★★★★★☆☆☆ 7')
expect(formatValue({ fieldtype: 'Rating', max_value: 100 }, 40)).toBe('40') // over 10: no star row
expect(formatValue({ fieldtype: 'Rating' }, 3.5)).toBe('★★★½☆ 3.5')
```

```python
@pytest.mark.parametrize(
    ("n", "out_of", "text"),
    [
        (2, 3, "★★☆ 2"),
        (7, 10, "★★★★★★★☆☆☆ 7"),
        (40, 100, "40"),
        (3.5, 5, "★★★½☆ 3.5"),
        (17, 5, "17"),
    ],
)
def test_rating_scale(n, out_of, text):
    assert ValueFormatter.rating(n, out_of) == text
```

- [ ] **Step 2:** Run `npx vitest run frontend/src/core/__tests__/formatValue.spec.ts` and `.venv/bin/python -m pytest grunt/i18n/tests/test_rating_format.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Scale over 10 is a plain number in all three places. `ValueFormatter.__call__` passes `getattr(field, "max_value", None)`, rounded, or 5. `Rating.vue` and `ListCell.vue` use `ratingMax`.
- [ ] **Step 4:** Run both again. Expected: PASS.

### Task 2: `appearance` on DocField, registry and resolver

**Files:** Create `frontend/src/core/fieldAppearances.ts`, `frontend/src/core/__tests__/fieldAppearances.spec.ts`. Modify `frontend/src/types/field.ts`, `frontend/src/core/listCellRegistry.ts`, `grunt/metadata/field.py`, `grunt/metadata/first_sync.py`, `vitest.config.ts` (add `field_appearances` to `APP_SPEC_GLOBS`). Test `tests/test_doctype_ext.py`, `tests/unit/test_core_field_appearance.py`.

**Interfaces:** Produces

```ts
export type AppearanceContext = 'form' | 'cell'
export interface FieldAppearance {
  name: string                    // 'radio', or '<app>/<name>'
  label: string
  icon: string
  types: string[]
  requires?: (keyof DocField)[]
  own_label?: boolean             // absent = false, whatever the type says
  table_inline?: boolean
  component: () => Promise<Component>
}
export function registerFieldAppearance(def: FieldAppearance): void
export function registerFrom(manifests: Record<string, unknown>, vues: Record<string, () => Promise<unknown>>): void
export function getAppearancesFor(fieldtype: string): FieldAppearance[]
export function supportsAppearance(name: string, fieldtype: string): boolean
export function missingRequirements(def: FieldAppearance, field: DocField): (keyof DocField)[]
export function resolveAppearance(field: DocField, context?: AppearanceContext): FieldAppearance | null
export function resolveFieldComponent(field: DocField, context?: AppearanceContext): Component
export function hasOwnLabel(field: DocField): boolean
// listCellRegistry.ts
export function resolveListCell(field: DocField): Component
```

Python: `DocField.appearance: str | None = None`.

- [ ] **Step 1: Failing frontend tests** (register fakes with `registerFrom` and made-up glob records)
  - `/x/components/field_appearances/dots/manifest.json` registers as `dots`; `/bench/apps/demo/field_appearances/dots/manifest.json` as `demo/dots`; both exist.
  - A manifest without `types`, or without `Field.vue`: skipped with `console.warn`, the rest still register.
  - `resolveFieldComponent` returns `getAsyncFieldComponent(type)` for: no `appearance`, unknown name, unsupported type, missing `requires`. The last three warn once per name and type, not per render.
  - `requires: ['min_value', 'max_value']` with `min_value: 0`: zero counts as set.
  - Context `cell`: the appearance only with `table_inline: true`, otherwise the default.
  - `hasOwnLabel({fieldtype: 'Check'})` is true; with an appearance without `own_label`, false.
  - The same field resolves to the same component instance twice (cached by name).
  - `resolveListCell` returns the type's cell when the appearance has none.
- [ ] **Step 2: Failing backend tests**
  - `merge_core`: stored field without `appearance`, JSON with `"radio"` gives `"radio"`.
  - `doctype_ext` `properties: {"status": {"appearance": "radio"}}` applies, and removing the extension restores `None`; follow the existing property tests in the file.
- [ ] **Step 3:** Run `npx vitest run frontend/src/core/__tests__/fieldAppearances.spec.ts` and `.venv/bin/python -m pytest tests/test_doctype_ext.py tests/unit/test_core_field_appearance.py`. Expected: FAIL.
- [ ] **Step 4: Implement.** Two globs as in `widgetRegistry.ts`: `@/components/field_appearances/*/` and `@apps/*/field_appearances/*/`. List cells are globbed eagerly in `listCellRegistry.ts`, because cells render synchronously. Add `"appearance"` to `_CORE_SYNCED_FIELD_ATTRS`.
- [ ] **Step 5:** Run again, plus `npm run typecheck`. Expected: PASS.

### Task 3: Use the resolver where fields are drawn

**Files:** Modify `FieldRenderer.vue`, `GruntDialog.vue`, `AutomationParams.vue`, `Table.vue`, `ReportGridView.vue`, `GruntDataTable.vue`, `ListCards.vue`, `LinkPreview.vue`. Create `frontend/src/core/renderer/__tests__/FieldRenderer.spec.ts`.

**Interfaces:** Consumes `resolveFieldComponent`, `hasOwnLabel`, `resolveListCell`, `resolveAppearance` from Task 2.

| Place | Call |
|---|---|
| `FieldRenderer`, `GruntDialog`, `AutomationParams` | `resolveFieldComponent(field)`; labels through `hasOwnLabel(field)` |
| `Table` cell, `ReportGridView` editor | `resolveFieldComponent(field, 'cell')` |
| `GruntDataTable`, `ListCards`, `LinkPreview`, `ReportGridView` cells | `resolveListCell(field)` |
| `BulkActionDialogs`, bulk edit in `Table`, `ValueMapping`, filters | unchanged |

- [ ] **Step 1: Failing tests** for `FieldRenderer`: a registered fake appearance is drawn; changing `field.appearance` swaps it (this is what `frm.set_df_property` does); a Check with a fake appearance without `own_label` gets the outer label; an unknown appearance draws the default.
- [ ] **Step 2:** Run `npx vitest run frontend/src/core/renderer`. Expected: FAIL.
- [ ] **Step 3: Implement** by the table. In `Table.vue` the hardcoded Check cell stays, except when `resolveAppearance(f, 'cell')` finds one. `INLINE_TYPES` doesn't change. `GruntDialog` keeps its HTML and Table exceptions and the `'Data'` default.
- [ ] **Step 4:** Run the whole `npx vitest run`. Expected: PASS.

### Task 4: The designer

**Files:** Create `frontend/src/pages/studio/builder/sections/AppearancePicker.vue`, `frontend/src/pages/studio/builder/__tests__/AppearancePicker.spec.ts`. Modify `DisplaySection.vue` (picker first), `PropertiesPanel.vue`, `CanvasFieldCard.vue`, `grunt/i18n/extract.py`. Test `grunt/i18n/tests/test_extract_appearances.py`.

**Interfaces:** Consumes `getAppearancesFor`, `supportsAppearance`, `missingRequirements`, `resolveAppearance`. Produces `typeChangePatch(field: DocField, next: string): Partial<DocField>` in `fieldAppearances.ts`.

- [ ] **Step 1: Failing tests**
  - Picker: hidden for a type with no appearances and nothing stored; lists "Default" and the matching ones; "Default" writes `null`; a stored unknown name is shown as "{name} (not available)"; with missing `requires` it shows "Set first: Min, Max".
  - `typeChangePatch`: Select with `radio` to Data gives `{ fieldtype: 'Data', appearance: null }`; Int with `slider` to Float gives only `{ fieldtype: 'Float' }`.
  - Python: `demo/field_appearances/dots/manifest.json` with `"label": "Dots"` is extracted with origin `demo`.
- [ ] **Step 2:** Run `npx vitest run frontend/src/pages/studio/builder` and the Python test. Expected: FAIL.
- [ ] **Step 3: Implement.** `changeType` sends the patch in one `builder.updateField` call. The canvas loader is `resolveAppearance(field)?.component ?? designerPreview ?? getFieldLoader(...)`. The extractor reads `label` from `manifest.json` under a `field_appearances` folder, with the kind used for DocType field labels.
- [ ] **Step 4:** Run again. Expected: PASS.

### Task 5: `radio`, `buttons`, `switch`, `yes_no`

**Files:** Create the four folders in `frontend/src/components/field_appearances/`, `frontend/src/core/composables/useSelectField.ts`, `frontend/src/components/ui/radio-group/`, `frontend/src/components/field_appearances/__tests__/choice.spec.ts`. Modify `frontend/src/components/fields/Select/Select.vue`.

**Interfaces:** Produces `useSelectField(props: BaseFieldProps)` returning `{ options, optionsWithCurrent, current, readonly, clearable }`; `optionsWithCurrent` adds a stored value missing from `options` at the end.

| Name | Label | Types | Manifest | UI |
|---|---|---|---|---|
| `radio` | Radio buttons | Select | | `RadioGroup`, wraps, clear button |
| `buttons` | Buttons | Select | `table_inline` | `ToggleGroup type="single"` |
| `switch` | Switch | Check | `own_label` | `Switch` with the label beside it |
| `yes_no` | Yes / No | Check | | `RadioGroup`, `t('Yes')`, `t('No')` |

- [ ] **Step 1: Failing tests**
  - `radio`, `buttons`: a click emits the raw option value for `new|Star`, the caption comes from `option_labels`; a removed option is still shown and selected; nothing is emitted on mount; `disabled` and `read_only` block the click.
  - Optional field: clearing emits `null`. Required: no clear button in `radio`, and a second click on the chosen one in `buttons` emits nothing and keeps it pressed.
  - `buttons` and `radio` on the status field show the `statusToneClass` colours.
  - `switch`, `yes_no`: emit `true` / `false`; `null` is shown as off / "No".
- [ ] **Step 2:** Run `npx vitest run frontend/src/components/field_appearances`. Expected: FAIL.
- [ ] **Step 3: Implement.** Add the primitive with `npx shadcn-vue@latest add radio-group` and check that `git status` shows no other `ui/` file changed. `Select.vue` moves to `useSelectField` and keeps using `options`, so its look doesn't change.
- [ ] **Step 4:** Run the whole `npx vitest run`. Expected: PASS.

### Task 6: `numbers`, `smileys`, `slider`

**Files:** Create the three folders, `ListCell.vue` for `numbers` and `smileys`, `frontend/src/components/ui/slider/`, `frontend/src/components/field_appearances/smileys/faces.ts`, `frontend/src/components/field_appearances/__tests__/scale.spec.ts`.

**Interfaces:** Consumes `ratingMax` (Task 1). Produces `faceIndex(n: number, max: number): 0 | 1 | 2 | 3 | 4` = `max === 1 ? 4 : Math.round(((n - 1) / (max - 1)) * 4)`; `sliderStep(field: DocField): number`.

| Name | Label | Types | Manifest | UI |
|---|---|---|---|---|
| `numbers` | Numbers | Rating | | buttons 1..max, wraps; list: `7 / 10` |
| `smileys` | Smileys | Rating | | one face per step (`Angry`, `Frown`, `Meh`, `Smile`, `Laugh`); list: the face and the number |
| `slider` | Slider | Int, Float, Percent | `requires: [min_value, max_value]` | `Slider`, the number beside it, clear button |

- [ ] **Step 1: Failing tests**
  - `numbers` with `max_value: 10` draws 10 buttons; a click on 7 emits `7`; a second click emits `null`, or nothing when required.
  - `numbers`, `smileys` with 3.5: nothing pressed, "3.5" shown beside, nothing emitted.
  - `faceIndex`: (1,5) is 0, (3,5) is 2, (5,5) is 4, (1,3) is 0, (3,3) is 4, (1,1) is 4. Each face button is named `t('Rate {n}', { n })`.
  - `sliderStep`: Int is 1, `precision: 2` is 0.01, a Float 0..1 without precision is 0.01, 0..100 is 1.
  - `slider`: `null` shows "—", not the minimum; 150 with `max_value: 100` shows 150; neither emits on mount; ArrowRight from 10 with step 1 emits `11`; steps of 0.1 emit `0.3`, not `0.30000000000000004`.
- [ ] **Step 2:** Run `npx vitest run frontend/src/components/field_appearances`. Expected: FAIL.
- [ ] **Step 3: Implement.** `npx shadcn-vue@latest add slider`. Without a precision the step is `(max - min) / 100`; values go through `roundToPrecision(n, field.precision ?? 10)`.
- [ ] **Step 4:** Run again. Expected: PASS.

### Task 7: Guide, catalog, full check

**Files:** Create `docs/guide/field-appearances.md`. Modify `grunt/i18n/locales/uk/LC_MESSAGES/grunt.po`, the header of `fieldRegistry.ts`.

- [ ] **Step 1: Guide**: choosing an appearance, `set_df_property`, and a complete app example (`apps/<app>/field_appearances/<name>/` with both files), the manifest keys, the rules from Global Constraints, the fallback.
- [ ] **Step 2: Catalog**: Ukrainian for every new string.
- [ ] **Step 3: Checks**: `npx vitest run`, `npm run typecheck`, `npm run lint`, `.venv/bin/python -m pytest`, `.venv/bin/python -m grunt.cli.main lint`. Expected: all pass.
- [ ] **Step 4: Prove the app path**: put the guide's example temporarily into a bench app, run `npx vite build --outDir` into the scratchpad, find the component in the output, delete the example.
- [ ] **Step 5: In a browser**, on the user's running site: each of the seven appearances in the designer canvas, a form, a child table and a list, in light and dark; keyboard only; a phone width.
