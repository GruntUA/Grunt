# Workflow approvals: several approvers, taken from the document (#362)

## Why

A workflow transition is taken by one person holding a role. A draft decision needs several visas, from people named for that very document, and a record of who approved what. Today the apps have only a status "На погодженні" or a free-text field "Погодив" anyone with write access can fill in.

## Goals

- A transition that happens only after all, or N, of its approvers have approved.
- Approvers named in the document, or anyone holding a role.
- An approval sheet: who, when, decision, comment; printable.
- Used in `official_documents`, `hrm`, `letter` and `inventory`.

**Not now** (separate issues): substitution during leave and forwarding; approval of changes to master data; approval one after another (several states do it today); electronic signature on a visa (`esign`).

**Must not happen:** an approval counted for a text the approver has not seen; a document stuck because an approver has no account; existing documents or imports that stop working.

## Approaches

1. **Extend the transition; the core keeps the approvals (chosen).** Permissions, notifications, "Awaiting me" and history already hang on transitions.
2. An approvals table in each app: quick for one app, the rules are repeated in every one.
3. A separate approval process beside the workflow: most flexible, but a document gets two parallel states.

## Settings on WorkflowTransition

| Property | Meaning |
|---|---|
| `approvers_field` | path to the approvers' users: `approvers.user` (table), `approver.user_id` (through a link). Empty: holders of `allowed_roles` |
| `approvals_needed` | how many different people must approve. 0: all of `approvers_field`. Without `approvers_field`: 0 and 1 both mean an ordinary button |
| `is_rejection` | refuses the document: one person is enough, the decision is stored as Rejected |

With `approvers_field` set, only those people may take the transition; `allowed_roles` is not checked and System Manager gets no exception. A transition with neither property works as today.

The core ships a child DocType `Approver` (one field, `user`) for apps that need a list.

## Rules

- **Approve.** The button records the approval. The document changes state only with the last one needed, as a normal transition by that person: `validate`, hooks, notifications, `number_on_state`.
- **Reject** is an ordinary transition out of the state, usually with `require_comment`. It has `is_rejection`: any one approver can send the document back.
- **Leaving the state** closes the round. Coming back starts a new one; earlier rounds stay on the sheet.
- **An edit cancels the approvals** already given in this round, whoever made it. The sheet shows them as cancelled, and those approvers are asked again. A save that changes nothing, comments, and a change to the list of approvers itself do not cancel. The system user's saves do not either.
- **Changing the list:** an added person is waited for; a removed person's approval no longer counts. If those left have all approved, the next approver's or editor's save completes the transition.
- **Checked on entering the state:** the list is not empty, everyone on it has an active account, `approvals_needed` is not above their number, and with `deny_self_approval` the author is not on it. Otherwise the transition is refused, naming the people.
- **One person, one approval** per round and transition; a unique key covers two clicks at once. Two last approvals at the same moment move the document once.
- **Access.** Approvers get read access to the document by a `SharedWith` row, kept afterwards. They need no write permission: the core applies the final transition for them, and only the state, `update_field` and `prompt_fields` are written.
- **Nobody writes approvals by hand:** `WorkflowApproval` is read-only for all and removed only with the document.

## Storage

`WorkflowApproval`: `ref_doctype`, `doc_id`, `state`, `action`, `round`, `user`, `decision` (Approved / Rejected), `comment`, `decided_at`, `cancelled_at`. Full names are read at display time.

## What people see

- **Form:** the button as now. After approving, it disappears for that person. The sidebar has an "Approvals" section: "2 of 3", then each approver with the decision and time, or "waiting". Built with `sidebar_sections`, no new Vue page.
- **Approval sheet:** a print format available on any DocType with such a transition, and `approvals(doc)` for an app's own print formats.
- **"Awaiting me" and "Next actors":** only those who have not approved yet.
- **New Notification event `on_approval`:** each approval or cancellation, before the state changes.

## In the apps

| App | Document | Approvers | Change |
|---|---|---|---|
| `official_documents` | OfficialDocument | new table, all | workflow Проект → На погодженні → Підписано → Опубліковано → Архів; "send back" to Проект |
| `hrm` | LeaveRequest | one `approver` (Employee), prefilled from a new `Department.head` | Чернетка → На розгляді → Схвалено / Відхилено; "Погоджено" and its date are filled in by the core |
| `letter` | OutgoingLetter | new table, all | new state "На погодженні" between Чернетка and Підписано |
| `inventory` | AgentCommand | one other IT administrator | Pending → Approved / Rejected, not by the author; a command whose template has `requires_approval` goes to the agent only when Approved |

- **Approval stays optional** in `official_documents` and `letter`: direct "Підписати" and "Опублікувати" remain, since many documents arrive already signed on paper.
- **OfficialDocument:** new documents start as "Проект" instead of "Опубліковано". The number is required from "Підписано", not already on "На погодженні". The import from files keeps its choice of status. Existing documents keep theirs.
- **hrm:** an employee without a linked user can't be an approver; the message says so. Requests are still entered by HR: self-service is not part of this.
- **Not changed:** `HromsStaffingTable` (approved by an order outside the system), `AwardPetition` (no status), `mlt_portal` and `IncomingLetter` (one person decides).

## Delivery

Core first, then one pull request per app, `official_documents` first. Each app requires the core version that has this and adds the workflow to existing sites at startup, without touching one an administrator has already made for the same DocType.

Tests cover every rule above, two approvals at once on PostgreSQL included, and for each app an upgrade of a site with existing documents.
