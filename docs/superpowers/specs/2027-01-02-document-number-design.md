# Gapless document number, given on registration (#358)

## Why

A registration journal must have no holes. Today a number comes from the document's name, so a draft takes one at creation and deleting it leaves a gap. In `letter` the outgoing number is cut out of `ВИХ-2026-0011`; the incoming one has its own counter, already apart from the names (35 and 37 on the dev site).

The name stays a technical id, as now. The official number becomes a separate field that the core fills.

## Settings on the DocType

| Property | Meaning |
|---|---|
| `number_field` | the field holding the number: Data, read-only. Empty: the feature is off |
| `number_pattern` | as in `autoname`, with a counter: `.###`, `ВИХ-.####`, `.###./{dept}` |
| `number_period` | `Yearly` (default), `Monthly`, `Never`: when the count starts again from 1 |
| `number_on_state` | value of `status_field` that gives the number. Empty: on creation |
| `number_date_field` | Date whose value decides the period and the pattern's YYYY/MM/DD. Empty property: today |

A controller may override `async def get_number_pattern(self, day) -> str` when the pattern depends on data. `letter` needs it: the case index comes from `LetterCase`, and there may be none.

## Rules

- **When:** on insert without `number_on_state`, otherwise when the status *changes* to that value, by a workflow button or an edit. A document inserted already in that state gets its number at once. Old documents without a number are not numbered by an ordinary save.
- **Same transaction** as the document. A failed save takes no number. Registrations in one series wait for each other on the counter row; that is the price of no gaps.
- **Date:** an empty `number_date_field` is filled with the local today when the number is given; a value entered by a person is kept.
- **Never changes:** a given number survives a return to draft. Changing, clearing or typing one in is refused. On insert a submitted number is dropped, so a duplicate starts without one.
- **The date stays in its period.** With a number given, `number_date_field` may be corrected but not cleared or moved to another count.
- **A taken number is skipped** when the period can be told from `number_date_field`.
- **No deletion** of a numbered document: single, bulk, cascade, merge (`replace_with`) and fast delete. It is cancelled by a status instead.
- **The system user is exempt** from the last two rules (imports, migrations, retention), as with write guards. An import does not move the counter: set it in the existing counter dialog.
- **Counter key:** `<DocType>.<field>:<period>:<text before the counter>`, in `NamingSeries`. Changing the text after the counter doesn't restart the count.
- **Form:** until registration the empty field says "Assigned when the status becomes “Підписано”".

Direct SQL writes (`db.set_value`, `db.delete`) bypass this, like every document rule.

## letter

- Incoming: number on creation. Outgoing: on «Підписано»; `reg_date` is then no longer required or defaulted in a draft.
- New final state «Анульовано» in both workflows, since registered letters can't be deleted. A cancelled reply doesn't count as a reply to the incoming letter.
- Existing numbers stay, including those of the current drafts. Counters start from the highest number of each year.

`official_documents` is unchanged: its numbers are typed in.

## Approaches

1. **A number field filled by the core in the save pipeline (chosen).** Works for form, workflow, API and scripts; the name and every link to it stay.
2. **Rename the document on registration.** One identifier, but every link, file and open form would have to follow, and drafts need temporary names.
3. **A helper each controller calls.** Least core code, but every app would repeat the "once", "unchanged" and "not deleted" rules.

## Not included

Partitioned counters, reserving numbers, lettered numbers (`12-а`), refusing a back-dated registration, a gap report.
