# Link `on_delete` (#360) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a Link / MultiLink field declares what happens when its target is deleted: restrict, clear, cascade or ask.

**Architecture:** a new module, `grunt/document/on_delete.py`, plans the whole chain read-only and then applies it. `_prepare_delete` calls it after `replace_with`, so single, bulk, API and script deletes share it. `get_delete_impact` shows the same plan to the two existing dialogs.

**Tech Stack:** Python (Pydantic, SQLAlchemy async), pytest; Vue 3, shadcn-vue, Vitest.

**Spec:** docs/superpowers/specs/2027-01-01-link-on-delete-design.md

## Global Constraints

- A field without `on_delete` behaves exactly as before. No data migration.
- Values: `restrict`, `clear`, `cascade`, `ask`. Choices for `ask`: `clear`, `cascade`, `keep`, keyed `"<DocType>.<fieldname>"`.
- UI strings through `t('English key')` / `_()`, Ukrainian in `grunt/i18n/locales/uk/LC_MESSAGES/grunt.po`. UI from `components/ui`.
- Run from `apps/grunt`. No commit, push or branch switch: each task ends with green checks, the user commits. Don't start or restart `grunt serve`.

## Review Focus

1. A cycle (A → B → A, a tree parent, a document linking to itself): the delete ends. Task 2.
2. A refusal deep in a cascade: nothing at all is changed. Task 2.
3. A bulk selection where one document is refused and links to another that is deleted. Task 3.
4. The link sits in a child row of a document that is itself being deleted: it doesn't block. Task 2.
5. The impact request fails: the dialog doesn't offer a blind delete. Task 5.

---

### Task 1: The property

**Files:**
- Modify: `grunt/metadata/field.py` (beside `ignore_scope`), `grunt/metadata/registry.py` (`_validate_fields`), `grunt/metadata/first_sync.py` (`_CORE_SYNCED_FIELD_ATTRS`), `grunt/metadata/doctypes/DocField/DocField.json`, `doc_field.py`
- Test: `tests/test_on_delete.py`, `tests/unit/test_core_field_on_delete.py`

**Interfaces:**
- Produces: `DocField.on_delete: Literal["restrict", "clear", "cascade", "ask"] | None = None`

- [ ] **Step 1: Failing tests.** In the unit file, as `test_core_field_appearance.py` does: `merge_core(_dt(), _dt(on_delete="restrict")).fields[0].on_delete == "restrict"` on a Link field. In `tests/test_on_delete.py`, saving a DocType through `save_doctype` raises `HTTPException` 422 for: `clear` on a required Link; `cascade` on a MultiLink; any value on a Data field. `ask` on a required Link is accepted.
- [ ] **Step 2:** `uv run pytest tests/test_on_delete.py tests/unit/test_core_field_on_delete.py -q` fails.
- [ ] **Step 3: Implement.** The combination checks go into `DocTypeRegistry._validate_fields`, not a model validator: a stored definition must always load. Link is recognised by `has_trait("link")`, MultiLink by membership in `Meta.get_multilink_fields()`'s criterion. In DocField.json: a Select shown for Link and MultiLink, label "When the linked document is deleted".
- [ ] **Step 4:** the same command passes.

### Task 2: Plan and apply for a single delete

**Files:**
- Create: `grunt/document/on_delete.py`
- Modify: `grunt/document/mixins/lifecycle.py` (`_delete`, `_prepare_delete`), `grunt/document/base.py` (`delete`), `grunt/document/api.py` (`delete_doc`)
- Test: `tests/test_on_delete.py`

**Interfaces:**
- Consumes: `DocField.on_delete`
- Produces:

```python
type Ref = tuple[str, str]          # (doctype, name)
type LinkActions = dict[str, str]   # "<DocType>.<fieldname>" -> clear | cascade | keep

@dataclass
class Group:
    doctype: str                    # DocType holding the field (a child DocType for a row)
    field: DocField
    policy: str                     # restrict | clear | cascade | ask | keep
    names: list[str]                # rows holding the link
    parent_doctype: str | None      # set for a child row
    choices: list[str]              # what `ask` allows here; [] for other fields

@dataclass
class Plan:
    deleting: set[Ref]              # the roots and everything the cascade reaches
    dependents: list[Ref]           # cascade documents, nearest first
    groups: list[Group]             # an answered `ask` has the chosen policy

def has_rules(doctypes: list[Any], target: str) -> bool
async def plan_delete(session, doctype: str, names: Iterable[str], *,
                      link_actions: LinkActions | None = None,
                      deleting: set[Ref] | None = None) -> Plan
async def apply_plan(session, engine, plan: Plan) -> None   # raises before any write
```

`_delete`, `_prepare_delete`, `Document.delete` and `documents.delete_doc` gain keyword `link_actions: LinkActions | None = None`; the first two also `deleting: set[Ref] | None = None`.

- [ ] **Step 1: Failing tests.** DocTypes `OdTarget`, `OdRow` (child) and one source DocType per policy, built like `tests/test_replace_on_delete.py`.
  - `test_empty_policy_keeps_the_link`
  - `test_restrict_refuses_and_names_the_doctype_and_count`: 409, target still there
  - `test_clear_empties_the_field_and_leaves_a_version`
  - `test_clear_removes_only_the_matching_multilink_entry`
  - `test_cascade_deletes_dependents_through_their_hooks_and_trash`: `after_delete` seen, a `DeletedDocument` row exists
  - `test_cascade_in_a_child_table_removes_the_row_only`
  - `test_restrict_two_levels_down_changes_nothing`
  - `test_cycle_and_self_link_end`
  - `test_child_row_of_a_document_being_deleted_does_not_block`
  - `test_cascade_without_delete_permission_is_refused`: 403, all documents remain
  - `test_ask_without_a_choice_is_refused`: 409
  - `test_ask_applies_clear_cascade_and_keep` (parametrized)
  - `test_choice_cannot_override_restrict`, `test_clear_choice_on_a_required_field_is_refused`: 409, 400
  - `test_replace_with_wins_over_restrict`
- [ ] **Step 2:** `uv run pytest tests/test_on_delete.py -q` fails.
- [ ] **Step 3: `plan_delete`.** Breadth-first over `deleting`, starting from the roots; read-only. For every DocType with a table, take the Link fields whose `options` is the target and that have a policy, plus MultiLink rules through `MULTI_LINK_TABLE.parent_field`. Evaluate `restrict`, `ask` and `clear` after the walk has finished, leaving out rows that belong to a document in `deleting` (for a child row: its parent). Chunk IN lists by 500.
- [ ] **Step 4: `apply_plan`.** First raise 409 for `restrict` and unanswered `ask` groups, one message with every group. Then, inside `session.begin_nested()`: clear fields and remove child rows, then delete `plan.dependents` in reverse order with `_delete(deleting=plan.deleting)`. For each changed document (the parent of a row): `load_document` before and after, then `record_update_changes`, `fire_update_services`, `link_service.sync_links` and `written`.
- [ ] **Step 5: Wire it** into `_prepare_delete` after `_repoint_references` and before `fire("before_delete")`.
- [ ] **Step 6:** `uv run pytest tests/test_on_delete.py tests/test_replace_on_delete.py -q` passes.

### Task 3: Bulk and fast delete, API

**Files:**
- Modify: `grunt/document/collection.py` (`bulk_delete`), `grunt/document/update_side_effects.py` (`bulk_delete_one_by_one`), `grunt/document/bulk_ops.py` (`run`, `run_fast_delete_all`), `grunt/document/api.py` (`bulk_delete_docs`), `grunt/api/v1/docs/crud.py`, `grunt/api/v1/documents.py`
- Regenerate: `frontend/src/core/scripting/methods.generated.*` with the command at `grunt/cli/app.py:833`
- Test: `tests/test_on_delete.py`

**Interfaces:**
- Consumes: Task 2
- Produces: `link_actions` on `bulk_delete_docs`, RPC `bulk_delete` and `delete_doc` (an object), and on `DELETE /docs/{doctype}/{id}` as a JSON query parameter (400 when it isn't a JSON object)

- [ ] **Step 1: Failing tests.**
  - `test_bulk_documents_linking_each_other_are_deleted_together`
  - `test_bulk_reports_the_restricted_one_and_deletes_the_rest`
  - `test_bulk_refused_document_still_protects_its_target`: A is refused by a write guard and has a `restrict` link to B; the batch fails and both remain
  - `test_bulk_passes_choices`
  - `test_fast_delete_is_refused_when_a_rule_points_here`: nothing deleted, the error is sent in `bulk_delete_done`
  - `test_rest_delete_takes_link_actions`, `test_rest_delete_rejects_bad_json`
- [ ] **Step 2:** run, they fail.
- [ ] **Step 3: Implement.** Every document of the batch is prepared with `deleting` set to all batch refs. When any was refused, plan and apply once more for the prepared ids with only those in `deleting`; a refusal there fails the whole batch. A document the cascade of an earlier one has already deleted is skipped without an error.
- [ ] **Step 4:** `uv run pytest tests/test_on_delete.py tests/test_bulk_delete_pipeline.py -q` passes.

### Task 4: Impact, and the core's own fields

**Files:**
- Modify: `grunt/document/links.py` (`get_delete_impact`), `grunt/api/v1/document/meta.py`, the JSON of `File`, `FileFolder`, `UserRoleProfile`, and `file_folder.py`, `storage_remote.py`, `role_profile.py`
- Test: `tests/test_on_delete.py`

**Interfaces:**
- Produces: `get_delete_impact(..., link_actions=None)`; each group also has `policy: "restrict" | "clear" | "cascade" | "ask" | "keep"`, `key: "<DocType>.<fieldname>" | null` and `choices: string[]` (without `cascade` when the user's roles give no delete right on the DocType). An answered `ask` keeps its `choices` and reports the chosen policy. The result also has `blocked: bool`.

- [ ] **Step 1: Failing tests.** `test_impact_reports_the_policy_of_each_group`, `test_impact_follows_the_chosen_cascade` (a second-level group appears only after the choice), `test_impact_total_counts_fields_without_a_rule` (as today), `test_folder_with_files_is_refused`, `test_used_storage_remote_is_refused`, `test_assigned_role_profile_is_refused`.
- [ ] **Step 2:** run, they fail.
- [ ] **Step 3: Implement.** Groups with a rule come from `plan_delete`, the others from the existing scan. Set `restrict` on `File.folder`, `FileFolder.parent_folder`, `File.storage_remote`, `UserRoleProfile.role_profile`; remove the matching checks, keep `is_home`.
- [ ] **Step 4:** `uv run pytest tests/test_on_delete.py tests/test_replace_on_delete.py -q` and the storage and role-profile tests pass.

### Task 5: Dialogs

**Files:**
- Create: `frontend/src/core/composables/useDeleteImpact.ts`, `frontend/src/components/views/DeleteImpactPanel.vue`
- Modify: `FormModals.vue`, `BulkActionDialogs.vue`, `core/api/docs.ts`, `useDocument.ts`, `useFormActions.ts`, `useBulkDeleteProgress.ts`, `pages/desk/DocTypeForm.vue`
- Test: `frontend/src/components/views/__tests__/DeleteImpactPanel.spec.ts`

**Interfaces:**
- Produces: `interface DeleteOptions { replaceWith?: string; linkActions?: Record<string, string> }`, which replaces the `replaceWith?: string` argument along the whole path; `useDeleteImpact(doctype, ids)` returning `{ impact, loading, failed, replaceWith, linkActions, acknowledged, canDelete, options, open, reset }`

Both dialogs hold the same impact code today; it moves into the composable and the panel.

- [ ] **Step 1: Failing tests.** Delete is disabled while a group has `restrict`, and while an `ask` has no choice; picking a choice calls `getDeleteImpact` with `link_actions`; `cascade` and `keep` need the checkbox, `clear` alone doesn't; a valid replacement enables Delete despite `restrict`; a failed impact request shows an error with "Retry" and keeps Delete disabled.
- [ ] **Step 2:** `npx vitest run src/components/views/__tests__/DeleteImpactPanel.spec.ts` from `frontend` fails.
- [ ] **Step 3: Implement.** Line captions: "Blocks deletion", "Will be deleted", "Will be emptied", "Link will become invalid". Choices: "Empty the field", "Delete these documents", "Leave as is". `handleDelete` shows the server's message instead of only "Delete error".
- [ ] **Step 4:** the same command passes.

### Task 6: Designer, docs, full check

**Files:**
- Modify: `LinkSection.vue`, `frontend/src/types/field.ts`, `core/fieldAppearances.ts` (`typeChangePatch`), `skills/grunt-doctypes/SKILL.md`, `grunt.po`
- Create: `docs/guide/link-on-delete.md`
- Test: `frontend/src/pages/studio/builder/__tests__/LinkSection.spec.ts`, `AppearancePicker.spec.ts`

- [ ] **Step 1: Failing tests.** The select writes the value, and `null` for "Keep the link"; `clear` is disabled for a required field and `cascade` is absent for MultiLink; `typeChangePatch` drops `on_delete` when the new type is neither Link nor MultiLink, and drops `cascade` on a change to MultiLink.
- [ ] **Step 2:** run, they fail.
- [ ] **Step 3: Implement** the select, the guide and the SKILL.md paragraph. Check that the panel shows `LinkSection` for MultiLink too. Run `grunt i18n extract` and translate the new strings.
- [ ] **Step 4:** `mise lint` and `mise run test-changed` are green.
