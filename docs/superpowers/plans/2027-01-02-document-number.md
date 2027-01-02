# Document number (#358) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** the core gives a document its official number on registration, without gaps.

**Architecture:** a new module, `grunt/naming/numbers.py`, holds the rules. The write pipeline (`grunt/document/mixins/lifecycle.py`) calls it from `_before_store` and `_prepare_delete`. Counters reuse `NamingService` and the `NamingSeries` table. `letter` then drops its own numbering.

**Tech Stack:** Python (Pydantic, SQLAlchemy async), pytest; DocType form scripts (JS).

**Spec:** docs/superpowers/specs/2027-01-02-document-number-design.md

## Global Constraints

- A DocType without `number_field` behaves exactly as before.
- Counter key: `<DocType>.<field>:<period>:<text before the counter>`; period is `2027`, `2027-01` or empty.
- The system user (`SYSTEM_USER_ID`) is exempt from "never changes" and "no deletion".
- UI strings through `__('English key')` / `_()`, Ukrainian in `grunt/i18n/locales/uk/LC_MESSAGES/grunt.po`.
- Tasks 1-4 run from `apps/grunt`, task 5 from `apps/letter`. No commits or pushes: the user commits. Don't start or restart `grunt serve`. Leave the user's edit in `letter/scripts/merge_recipients_into_addressees.py` alone.

## Review Focus

1. The save fails after the number was taken (`after_save` throws): the next document gets that same number. Task 2.
2. Signed → returned to draft → signed again: same number, counter not moved. Task 2.
3. A draft of December signed in January: the new year's count and date. Task 2 (core), task 5 (letter).
4. "Duplicate" on a registered document: the copy has no number and can be deleted. Task 2.
5. First registration of a period by two people at once: two numbers, no error. Task 1.

---

### Task 1: Settings and counter

**Files:**
- Modify: `grunt/metadata/doctype.py` (after `naming_date_field`), `grunt/metadata/registry.py` (`_validate_fields`), `grunt/metadata/doctypes/DocType/DocType.json` (after `naming_counter`), `DocType.js` (`PICKERS`), `frontend/src/types/doctype.ts`, `grunt/naming/service.py`
- Create: `grunt/naming/numbers.py`
- Test: `tests/test_document_number.py`

**Interfaces:**
- Produces: `DocType.number_field`, `number_pattern`, `number_on_state`, `number_date_field`: `str | None = None`; `number_period: Literal["Yearly", "Monthly", "Never"] = "Yearly"`
- Produces: `number_key(doctype: str, fieldname: str, period: str, day: date, prefix: str) -> str` in `numbers.py`
- Produces: `NamingService.next_counter(prefix: str, session: AsyncSession) -> int`, the public name of `_next_counter` (update its callers in the core; keep no alias)

- [ ] **Step 1: Failing tests.** `number_key("L", "no", "Yearly", date(2027, 1, 5), "")` is `"L.no:2027:"`; Monthly `"L.no:2027-01:"`; Never with prefix `"A-"` is `"L.no::A-"`. Saving a DocType through `save_doctype` (as `tests/test_naming_rules.py` does) raises 422 when `number_field` is set and: the field is missing, not Data, or not read-only; `number_pattern` is non-empty without a counter or names an unknown `{field}`; `number_on_state` is set without `status_field` or isn't one of its options; `number_date_field` isn't a Date field. An empty `number_pattern` is accepted: the controller may supply it.
- [ ] **Step 2:** `uv run pytest tests/test_document_number.py -q` fails.
- [ ] **Step 3: Implement** the properties, `_validate_number(doctype)` beside `_validate_on_delete`, and `number_key`. Form fields go in "Naming and display"; all but `number_field` have `depends_on: "eval:doc.number_field"`. `PICKERS`: `number_field: 'text'`, `number_date_field: 'date'`.
- [ ] **Step 4: Concurrent first number.** Test: make the first `SELECT` of `next_counter` miss an existing row (monkeypatch), expect the next number and not `IntegrityError`. Implement: insert the first row in `session.begin_nested()`; on `IntegrityError` select again with the lock and increment.
- [ ] **Step 5:** the tests and `tests/test_naming_rules.py` pass.

### Task 2: Giving the number

**Files:**
- Modify: `grunt/naming/numbers.py`, `grunt/document/mixins/lifecycle.py` (`_before_store` and its two callers), `grunt/document/base.py` (beside `validate`)
- Test: `tests/test_document_number.py`

**Interfaces:**
- Consumes: `number_key`, `next_counter`
- Produces: `async def assign_number(doc: Any, dt: Any, existing: dict[str, Any] | None, session: AsyncSession, user: str) -> None`, changes `doc.data`
- Produces: `async def Document.get_number_pattern(self, day: date) -> str`, default the DocType's `number_pattern`
- `_before_store(self, dt, existing=None)`: calls `assign_number` first, so routes and formulas see the number

- [ ] **Step 1: Failing tests** on a DocType with `status` (Draft / Signed / Cancelled), `signed_on`, pattern `.###`, `number_on_state="Signed"`, `number_date_field="signed_on"`:
  - a draft has no number and its deletion moves nothing; signing gives `001`, the next one `002`;
  - inserted as Signed: numbered at once; without `number_on_state`: numbered on insert;
  - signing fills an empty `signed_on` with `local_today()`; a given `2026-12-30` is kept and counts in 2026, apart from 2027;
  - Signed → Draft → Signed keeps `001`, and the next document is `002`;
  - `after_save` throwing on the signing, then rollback: the next signing gets the same number;
  - an already Signed document without a number (written by SQL) stays without one after an ordinary save;
  - an ordinary user changing, clearing or typing in a number: 422. On insert a submitted number is dropped. The system user may do both;
  - a `{dept}` pattern with an empty `dept`: 422 naming the field's label; a controller's `get_number_pattern` is used; an empty pattern or one without a counter: 422.
- [ ] **Step 2:** they fail.
- [ ] **Step 3: Implement** `assign_number`, in this order: return without `number_field`; protect the stored number; return if there is one; check the trigger (`existing is None` or the status differs from the stored one); fill the date; build the pattern; take the counter; `format_name`. Reuse `MissingFieldValueError` handling as in `NamingService.generate`.
- [ ] **Step 4:** the tests pass, and so does `uv run pytest tests -q -k "naming or workflow or lifecycle or version"`.

### Task 3: No deletion

**Files:**
- Modify: `grunt/naming/numbers.py`, `lifecycle.py` (`_prepare_delete`, after `check_write`), `grunt/document/bulk_ops.py` (`run_fast_delete_all`, beside the link rules)
- Test: `tests/test_document_number.py`

**Interfaces:**
- Produces: `refuse_numbered_delete(dt: Any, existing: dict[str, Any], user: str) -> None`

- [ ] **Step 1: Failing tests.** Deleting a numbered document is refused and the message contains the number; the same with `replace_with` and through a `cascade` link, where nothing is deleted. In a bulk delete the draft goes and the numbered one stays with an error. Fast delete is refused for any DocType with `number_field`. The system user may delete.
- [ ] **Step 2:** they fail. **Step 3:** implement. **Step 4:** they pass, with `tests/test_on_delete.py`.

Message: `“%(name)s” is registered under No. %(number)s and can't be deleted: cancel it instead`.

### Task 4: Form hint, documentation, translations

**Files:**
- Modify: `grunt/metadata/doctypes/DocType/global_form.js`, `grunt.po`, `skills/grunt-naming/SKILL.md`, `skills/grunt-doctypes/SKILL.md`
- Create: `docs/guide/document-number.md`
- Test: `tests/unit/test_file_scripts.py` or the Vitest spec that already loads form scripts, whichever can run `on_load`

- [ ] **Step 1: Failing test:** with `number_field` set and empty, its placeholder becomes `Assigned when the status becomes “Signed”`, or `Assigned on save` without `number_on_state`. Other DocTypes are untouched.
- [ ] **Step 2: Implement** with `frm.set_df_property(field, 'placeholder', …)`.
- [ ] **Step 3:** write the guide: settings, an example, cancelling instead of deleting, setting the counter after an import, the `get_number_pattern` hook. Translate the new strings only.
- [ ] **Step 4:** `uv run grunt lint`, the full `uv run pytest -q`, and `npm run test` and the type check in `frontend` are green.

### Task 5: letter

**Files:**
- Modify: `letter/cases.py`, `IncomingLetter.{json,py}`, `OutgoingLetter.{json,py}`, `letter/reply.py`, `letter/fixtures/02_workflow.json`, `letter/hooks.py`, `pyproject.toml` (the minimum Grunt version)
- Create: `letter/number_counters.py`
- Test: `tests/test_cases.py`, `tests/test_reply.py`, `tests/test_numbers.py`

**Interfaces:**
- Consumes: the DocType properties, `Document.get_number_pattern(day)`, `number_key`, `naming_service.current` / `set_current`
- Produces: `async def number_pattern(kind: str, day: date) -> str` in `cases.py`: `.###./17-07`, or `.###` without a case; the case is that of `day.year`, else the latest earlier one
- Produces: `async def raise_counters() -> None` in `number_counters.py`, run from `on_startup`

- [ ] **Step 1: Failing tests.** Incoming is numbered on creation, outgoing on «Підписано»; a deleted draft leaves no gap. The expectations of `test_cases.py` stay, with outgoing letters signed first. A draft created last year and signed now has this year's date and number. `raise_counters` with letters `013/32-04` and `018/32-04` of 2026 sets that year's counter to 18, skips empty numbers, never lowers a counter, and changes nothing on a second run.
- [ ] **Step 2: Implement.** Both DocTypes: `number_field: reg_number`, `number_date_field: reg_date`; outgoing also `number_on_state: Підписано`, and `reg_date` loses `required` and `default`. Remove `_sequence`, the private counter and the number part of `register`; setting `letter_case` on insert stays.
- [ ] **Step 3: «Анульовано».** Add it to the `status` options and both workflows as a final state, action «Анулювати», role Діловод: from Підписано and Відправлено, and from Чернетка only with a `reg_number`; incoming from Отримано and На виконанні. It joins `_DONE` in `IncomingLetter.py`, so open assignments close.
- [ ] **Step 4: Replies.** Tests first: a reply without a number shows as `Чернетка`, not `№None - Чернетка`; a cancelled reply is left out of `reply_status`.
- [ ] **Step 5:** `uv run pytest -q` in `apps/letter` and lint are green. Run `raise_counters` on a copy of the dev site's database in the scratchpad: outgoing 2026 is 18, incoming 2026 is 35.
