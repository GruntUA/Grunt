# Workflow approvals: core implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A workflow transition can wait for the approval of several people named in the document.

**Architecture:** A new module `grunt/workflow/approvals.py` resolves approvers, keeps `WorkflowApproval` rows and tells whether a transition is complete. The engine asks it before applying a transition; the write pipeline's workflow extension cancels approvals on an edit. Inbox, next actors, sidebar and print read the same status.

**Tech Stack:** Python 3.15, SQLAlchemy async, Pydantic; form scripts in `global_form.js`; pytest, vitest.

**Spec:** `docs/superpowers/specs/2027-01-02-workflow-approvals-design.md`

Covers the core only. Each app gets its own short plan once the names below are in code: `official_documents`, `inventory`, `hrm`, `letter`.

## Global Constraints

- Base: `develop` with #564 merged; branch `feat/workflow-approvals`. No worktree. Commits and the PR only when the user asks; no Claude attribution.
- A transition without `approvers_field` and with `approvals_needed` 0 or 1 behaves exactly as today.
- With `approvers_field` only those people may take the transition; no exception for System Manager.
- Every UI string is English through `_()` / `t()`, with a Ukrainian translation in `grunt.po`.
- No `noqa`; `grunt lint` clean. No new Vue page.
- SQLite, PostgreSQL and MySQL.

## Calls made in this plan

- `prompt_fields`, `on_edit` and a transition needing more than one approval can't be combined: an earlier approver's dialog values would be lost. `Workflow.validate` refuses it.
- A cancellation or leaving the state ends the **round**; the next approval starts round + 1. This keeps the unique key simple.
- The share row is made only for approvers who can't read the document already, so staff don't get a second notification.
- The final save runs under `ignoring_permissions`, which stamps `modified_by` with the approver. Controllers read the person from the new `current_transition().user`, not from the session.

## Review Focus

- Two approvers press the last button together: one state change, both approvals kept (Task 2).
- The form sends the whole document: a save without real changes must not cancel approvals (Task 3).
- An approver is deactivated while the round is open: they are still waited for, and the sheet says the account is inactive; the list can be changed (Task 3).
- An approver without any role opens the document, approves, and gets no write access by it (Task 2).
- A workflow changed while approvals are being collected: counted against the current settings, no crash on a removed action (Task 2).

---

### Task 1: Settings, storage and approver lookup

**Files:**
- Create: `grunt/workflow/approvals.py`, `grunt/metadata/doctypes/Approver/`, `grunt/metadata/doctypes/WorkflowApproval/`, `tests/test_workflow_approvals.py`
- Modify: `grunt/metadata/doctype.py` (`WorkflowTransition`), `grunt/metadata/doctypes/WorkflowTransition/WorkflowTransition.json`, `grunt/metadata/doctypes/Workflow/workflow.py`

**Interfaces — produces:**
- `WorkflowTransition.approvers_field: str | None = None`, `approvals_needed: int = 0`
- `WorkflowApproval`: fields of the spec plus `closed_at`; `unique_together = [["ref_doctype", "doc_id", "round", "action", "user"]]`; no role may create, write or delete
- `needs_approvals(t: WorkflowTransition) -> bool`: `approvers_field` set or `approvals_needed > 1`
- `async approvers(doctype: str, doc: dict, t: WorkflowTransition) -> list[str]`: distinct `User` ids, in document order; `[]` without `approvers_field`
- `class ApprovalStatus(NamedTuple)`: `needed: int`, `approved: list[str]`, `waiting: list[str]`, property `complete: bool`
- `async status(doctype: str, doc: dict, t: WorkflowTransition) -> ApprovalStatus`

- [ ] **Step 1: Write failing tests.** Article as in `test_workflow_rules.py`, plus a table `approvers` (options `Approver`), a Link `boss` to a DocType with a `user_id` Link to User.
  - `test_approvers_from_table`: path `approvers.user`, rows A, B, A → `[A, B]`
  - `test_approvers_through_link`: path `boss.user_id` → `[A]`; empty link → `[]`
  - `test_path_of_three_parts`: `boss.department.head` is followed through both links
  - `test_needed_defaults_to_all`: three people, `approvals_needed` 0 → `needed == 3`; 2 → `needed == 2`
  - `test_plain_transition_needs_none`: 0 or 1 without a path → `needs_approvals` is `False`
  - `test_workflow_refuses_bad_settings`: unknown path, a path that doesn't end in a user, negative number, `on_edit` with approvals, `prompt_fields` with more than one approval → 422 naming the action
  - `test_rows_cannot_be_written_by_hand`: System Manager creating a `WorkflowApproval` → 403
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_workflow_approvals.py -q`. Expected: FAIL, no module `grunt.workflow.approvals`.
- [ ] **Step 3: Implement** the DocTypes, model fields, `Workflow.validate` and the functions above. A path step is a Link, or a Table as the first step only. Lookups run as system: an approver may be a person the reader can't see.
- [ ] **Step 4: Run** the same command. Expected: PASS.

### Task 2: Approving and the final transition

**Files:** Modify `grunt/workflow/engine.py`, `grunt/workflow/transition.py`, `grunt/workflow/approvals.py`; test `tests/test_workflow_approvals.py`

**Interfaces:**
- Consumes: Task 1
- Produces: `ActiveTransition.user: str | None = None`; `async approve(doctype, doc, t, user, comment) -> ApprovalStatus`; `async close_round(doctype, doc_id, state) -> None`; `async check_entry(workflow, doctype, doc, to_state) -> None`; `apply_transition` returns the document in its old state while approvals are missing

- [ ] **Step 1: Write failing tests.**
  - `test_moves_with_the_last_approval`: A approves → still "Review", one row; B → "Published", `validate` and `on_transition` ran once, `current_transition().user == B`, `modified_by == B`
  - `test_two_of_three`: the second approval moves it
  - `test_role_approvals`: no path, `approvals_needed` 2, two Editors → moves; the same Editor twice → 400
  - `test_only_named_people`: System Manager not on the list sees no button, and applying gives 400
  - `test_approver_without_roles`: can read after entry, can approve, `save_doc` gives 403
  - `test_reject_by_one`: "Return" with the same path and `approvals_needed` 1 → "Rework" at once, a `Rejected` row with the comment, the round closed
  - `test_new_round_after_return`: sent again → earlier approvals don't count and are still stored
  - `test_entry_refused`: empty list; inactive user; needed 3 of 2; author on the list with `deny_self_approval` → 400 naming the person, state unchanged
  - `test_final_state_checks_hold`: an empty `required_on_final` field → 422, and the last approval is not stored
  - `test_number_given_by_last_approval`: `number_on_state` = "Published" → numbered once
  - `test_settings_changed_meanwhile`: the action is renamed after the first approval → the new action starts from zero
  - `test_two_last_approvals_at_once` (two sessions, skipped on SQLite): one transition, two rows
- [ ] **Step 2: Run.** Expected: the new tests FAIL, Task 1's pass.
- [ ] **Step 3: Implement.** In `apply_transition`, for a transition that needs approvals: lock the document row (`with_for_update`), read its state again, insert the row, take `status`; not complete → return the document. Complete → today's path under `ignoring_permissions`, with the approver passed to `finish_transition`. `finish_transition` closes the round of the state left. `check_entry` runs for every transition into a state with approval transitions, then adds the shares. A rejection is a taken transition with `approvers_field` whose state also has another one still collecting approvals.
- [ ] **Step 4: Run** the file and `grunt/metadata/doctypes/DocType/tests/test_workflow*.py`. Expected: PASS, old tests unchanged.

### Task 3: Edits and changes to the list

**Files:** Modify `grunt/core_pipeline.py` (workflow extension), `grunt/workflow/approvals.py`; test as above

**Interfaces — produces:** `async after_edit(doctype, before: dict, after: dict, user: str) -> None`

- [ ] **Step 1: Write failing tests.**
  - `test_edit_cancels`: changed title → rows get `cancelled_at`; both approvers are asked again and can approve
  - `test_edit_of_a_child_row_cancels`
  - `test_unchanged_save_keeps`: the whole document sent back as read → nothing cancelled
  - `test_comment_keeps`
  - `test_list_change_keeps`: C added → C is waited for, A's approval stands; A removed → A's no longer counts
  - `test_list_change_completes`: A approved, B removed → the save moves the document
  - `test_new_approver_is_checked_and_gets_access`: inactive → the save is refused; active → can read
  - `test_system_save_keeps`
  - `test_deactivated_approver_is_still_waited_for`
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Compare as `guard.check_update` does (`_same`, without `_SYSTEM_FIELDS`), child tables by content. Only the first step of `approvers_field` counts as the list. Fields a controller derives on every save are compared as stored, so they cancel only when their value changes.
- [ ] **Step 4: Run.** Expected: PASS.

### Task 4: What people see

**Files:**
- Modify: `grunt/workflow/actors.py`, `grunt/workflow/inbox.py`, `grunt/core_hooks.py`, `grunt/notification/doctypes/Notification/Notification.json`, `grunt/api/v1/document/workflow.py`, `grunt/metadata/doctypes/DocType/global_form.js`, `grunt/print/renderer.py`, `frontend/src/core/api/docs.ts`
- Create: `grunt/print/templates/approval_sheet.html`
- Test: `tests/test_workflow_approvals.py`, `frontend/src/core/scripting/__tests__/globalFormScript.spec.ts`

**Interfaces — produces:** `async approval_rows(doctype, doc_id) -> list[dict]` with `user`, `full_name`, `decision`, `comment`, `decided_at`, `cancelled_at`, `round`, `active`; sidebar method `grunt.workflow.approvals.sidebar_rows`; print format key `approval_sheet`; `approvals` in the print context; Notification event `on_approval`

- [ ] **Step 1: Write failing tests.**
  - `test_button_gone_after_approving` and `test_inbox_only_waiting`: an approver without a role has the document under "Awaiting me" until they approve
  - `test_next_actors_only_waiting`
  - `test_sidebar_section`: "2 of 3", then a row per person; hidden when the DocType has no such transition
  - `test_on_approval_rule`: runs on an approval that doesn't complete and on a cancellation (`cancelled` true); only `on_transition` runs on the last one
  - `test_sheet`: all rounds, names, decisions, escaped comments; refused without read access
  - vitest: after an approval that doesn't complete, the form reloads its buttons and says how many are left; the "Approval sheet" action appears only with such a transition
- [ ] **Step 2: Run** pytest and `npx vitest run --root frontend globalFormScript` from `apps/grunt`. Expected: FAIL.
- [ ] **Step 3: Implement.** `get_workflow_transitions` adds `approvals: {"needed", "given"}` to such transitions.
- [ ] **Step 4: Run.** Expected: PASS.

### Task 5: Cleanup, guide, translations, full check

**Files:** Modify `grunt/workflow/approvals.py`, `docs/guide/workflow.md`, `docs/guide/notifications.md`, `skills/grunt-doctypes/SKILL.md`, `grunt/i18n/locales/uk/LC_MESSAGES/grunt.po`

- [ ] **Step 1: Write failing test** `test_rows_go_with_the_document`: deleting the document removes its approvals; restoring it from the trash starts with none; a copy has none.
- [ ] **Step 2: Implement**, run, expected PASS.
- [ ] **Step 3: Write** a section "Several approvers" in the guide with a complete example, and the Ukrainian strings.
- [ ] **Step 4: Run in parallel** the pytest suite in parts, vitest, vue-tsc and `grunt lint`. Expected: no failures.
- [ ] **Step 5: Review** of the whole change by one fresh reviewer; fix Critical and Important findings test-first, run the checks again.
