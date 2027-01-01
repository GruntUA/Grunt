# What happens to a link when its target is deleted (#360)

## Why

Deleting a document checks nothing today: links to it stay broken unless the person picks a replacement in the dialog. Apps that need more write it by hand in `before_delete` (`FileFolder`, `StorageRemote`, `RoleProfile`). A Link field should declare it.

## The property

`DocField.on_delete`, for Link and MultiLink:

| Value | When the target is deleted |
|---|---|
| empty | as today: the link stays |
| `restrict` | refused, listing "DocType · field: count" |
| `clear` | the field is emptied (MultiLink: the entry is removed), with a version entry. Not for a required field |
| `cascade` | the dependent document is deleted; in a child table only the row goes. Link only |
| `ask` | the person deleting chooses: clear, delete the dependents, or keep |

Existing fields have no value and behave as before. No data migration.

## Rules

- **Order:** `replace_with` first (nothing is left for the rules then); next the whole chain is planned without writing; any refusal stops there; only then changes. One transaction.
- **Cascade** uses the ordinary delete: hooks, guards, audit, trash. The user needs the delete permission on every dependent document, otherwise everything is refused. Cycles end: a document is planned once.
- **Documents deleted together** don't block each other (bulk selection, cascade chain). If one of a bulk selection is refused, its links to the others count again: those are checked anew without it, the rest of the selection is deleted.
- **`clear` and row removal** write directly, like `replace_with`: no write permission on the dependent is needed and its `before_save` / `after_save` don't run. Write guards still apply: a signed document makes the delete fail. Totals, formulas, version, search index and backlinks are updated.
- **`ask` without a choice** is refused like `restrict`; so API calls, scripts and "delete all matching" never lose anything silently.
- **Choices:** `link_actions`, a map `"<DocType>.<fieldname>" -> "clear" | "cascade" | "keep"`. It answers `ask` fields only; it can't override another rule. `clear` is refused for a required field, `cascade` for a MultiLink.
- **Fast delete** (SQL, no hooks) is refused when any field pointing at the DocType has a rule.
- Counts are shown even for documents the user can't read (as the dialog does today), names never.

## Dialog

The form and bulk dialogs already list what links to the document. Each line also gets its consequence: blocks / will be deleted / will be emptied / will become invalid. `ask` lines get a select. Changing a choice reloads the impact, because deleting dependents can reach further documents. Delete is disabled while something blocks or a choice is missing; the checkbox is required when something is deleted in cascade or becomes invalid. "Replace with" still overrides everything.

## Approaches

1. **Policy on the field, applied in the delete pipeline (chosen).** Works for form, bulk, API and scripts alike.
2. **Database foreign keys.** No hooks, trash or permissions; MultiLink and child rows don't fit; the schema has none today.
3. **Rule on the deleted DocType.** One place to look, but an app would have to edit another app's DocType to protect its own data.

For fields with no rule, refusing by default was considered and dropped: a user could not be deleted while any record mentions them.

## Core fields that get a rule

`File.folder`, `FileFolder.parent_folder`, `File.storage_remote`, `UserRoleProfile.role_profile`: `restrict`, replacing the hand-written checks. The home-folder check and `Comment` (its own rights for other people's replies) stay.

## Not included

DynamicLink; restoring a cascade as one unit (documents come back from the trash one by one); rules for the apps' own fields.
