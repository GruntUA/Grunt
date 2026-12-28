# Field appearances (#492)

The same value can be shown in different ways: a Select with 2-4 options is quicker as radio buttons than as a dropdown, a Check sometimes reads better as "Yes / No", a Rating can be stars, numbers or smileys. Today a field type has exactly one form component, so the only way to change the look is a new field type.

**Goal:** a field chooses its *appearance*. The field type keeps deciding what is stored, validated and filtered; the appearance only decides which Vue component draws it. Core ships several, and any app can add its own without changing the core.

## What the user sees

In the DocType designer, **Display → Appearance** lists what fits the field's type, and the canvas shows the result at once:

| Field type | Default | Other appearances in the first version |
|---|---|---|
| Select | dropdown | `radio`, `buttons` (segmented) |
| Check | checkbox | `switch`, `yes_no` |
| Rating | stars | `numbers`, `smileys` |
| Int / Float / Percent | number input | `slider` (needs `min_value` and `max_value`) |

The select is hidden when a type has only its default.

## Design

### 1. One property on DocField

`appearance: str | None = None` in `grunt/metadata/field.py` and `types/field.ts`. Empty means the type's own `<Type>.vue`, so existing DocTypes don't change and there is no data migration.

- Add it to `_CORE_SYNCED_FIELD_ATTRS` in `first_sync.py`.
- Another app can set it through `doctype_ext/` `properties`; the original value comes back when that app is removed.
- Client scripts can set it with `frm.set_df_property(field, 'appearance', 'radio')`.

The name avoids `view` (list views), `widget` (dashboards) and `variant` (buttons), which are already taken.

### 2. Appearances are discovered from folders

```
frontend/src/components/field_appearances/<name>/   core
apps/<app>/field_appearances/<name>/                apps, via the @apps glob
    manifest.json
    Field.vue       form component, same BaseFieldProps contract as today
    ListCell.vue    optional
```

```json
{ "label": "Slider", "icon": "sliders-horizontal", "types": ["Int", "Float", "Percent"], "requires": ["min_value", "max_value"] }
```

- `types`: one component can serve several field types.
- `requires`: field properties that must be set; the designer says which are missing.
- `own_label`: the component draws the label itself; replaces the type's value. `yes_no` needs the normal label, while the checkbox draws its own.
- `table_inline`: the component is compact enough for a table cell. Which types are edited in a cell at all is still decided by the type.
- An app's appearance is stored as `<app>/<name>` (`opendata/openness`), so names can't collide.

This follows `dashboard_widgets/`, which the core discovers the same way. Labels from these manifests go into the translation catalog.

### 3. One resolver instead of lookups by type

`getAsyncFieldComponent(fieldtype)` is called directly from the form, child tables, the report grid, dialogs and bulk edit. Add `resolveFieldComponent(field, context)` and `resolveListCell(field)`, and use them wherever a real DocField is drawn.

| Place | Component |
|---|---|
| Form, row sheet, dialogs, designer canvas | the appearance |
| Child table cell | the appearance if it declares `table_inline`, otherwise the default |
| List, cards, report cells, link preview | its `ListCell.vue`, otherwise the type's |
| Filters, bulk edit, report grid editor | always the default |
| Print, export, public pages | unchanged, they show the value |

The designer canvas prefers the appearance over the type's `DesignerPreview.vue`.

### 4. When it doesn't fit

- Unknown appearance (app removed), one that doesn't support the type, or missing `requires`: the default component and a console warning. A form never breaks over its look.
- The designer shows such a stored value as "not available" instead of dropping it silently.
- Changing the field type clears an appearance that the new type doesn't support.
- The server doesn't validate the name: appearances live in the frontend, and values are validated by type as before.

## Rules for every appearance

- Emits the same values as the default component of the type.
- Supports `disabled`, `read_only`, `error`, keyboard and screen readers; an optional field can be cleared.
- Option captions, icons and status colours come from the shared helpers (`fieldSelectOptions`, `STATUS_CONFIG`), not from copies.
- A Select value that is no longer in `options` stays visible.

## Found on the way

- Rating's `ListCell.vue`, `format.ts` and the server's `ValueFormatter.rating` always assume 5, while the form uses `max_value`. Fix this first: `numbers` makes 1-10 scales likely.
- Check stores an empty value as `false`, so `yes_no` can't show "not answered". That needs a Select, not an appearance.

## Alternatives considered

- **New field types (`RadioSelect`, `Slider`)**: duplicates storage, filters and validation, and changing the look becomes changing the type.
- **A component path in the field**: flexible, but the designer can't list what fits, and renaming a file breaks forms.

## Not in the first version

- Settings of an appearance (colour, icon, step). Add `appearance_options` when a real case needs it.
- Each user choosing their own appearance.
- Different appearances of one field in the form and in the list.
- Public web forms.

## Steps

- [ ] Fix the Rating scale in lists and text
- [ ] `appearance` on DocField, registry, resolver, fallback; replace the direct lookups
- [ ] Designer: select, live canvas, clearing on type change
- [ ] `radio`, `buttons`, `switch`, `yes_no`
- [ ] `numbers`, `smileys`, `slider`
- [ ] App appearances from `@apps`, a guide in `docs/guide`

**Done when:** an app adds an appearance with a folder alone; removing the app leaves the form working with the default component; fields without `appearance` look exactly as before.

Related: #356 (a replaceable date widget) could become an appearance of Date; date formatting outside the form stays there. From #370.
