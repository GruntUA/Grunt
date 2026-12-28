# Changelog

## v0.33.0 - 2026-12-28

### Breaking changes

- **security:** keep secrets out of save answers and version history (#551)
- **captcha:** ask for a CAPTCHA at sign-in, registration and in forms (#549)

### Features

- **storage:** check that an uploaded file is what its name says (#548)
- **apps:** show app icons on the installed apps page (#546)
- **fields:** choose how a field is displayed (#492) (#545)
- **palette:** form actions, recent documents and search in one DocType (#544)
- **list:** resize and pin list columns (#542)
- **table:** sort, filter and choose columns in child tables (#541)
- **list:** filter chips and AND/OR groups (#540)
- **doctype:** keep DocType changes on the site until written to the app's files

### Fixes

- **captcha:** do not hold a form for an optional widget still loading (#553)
- **captcha:** keep places apart per app and stop needless waits (#552)
- **security:** harden request handling and complete the access log (#547)
- **migrate:** plan the base column in a dry run on a site not migrated yet (#543)
- **schema:** refuse DocTypes that define a shared column differently (#539)

### Other

- replace the last noqa directives with code (#537)
- run the tests on pushes to develop (#536)
- share fixture data through functions and assert exact errors (#535)
- drop noqa directives for rules that are not enabled
- satisfy the security rules in code instead of noqa
- check workflows with zizmor and enable ruff's security rules

### Database migrations

- `0035_history_without_secrets`

## v0.32.1 - 2026-12-27

### Fixes

- **schema:** review fixes for unique_together - stale partial indexes, long table names, MySQL limits, field renames in Studio

## v0.32.0 - 2026-12-27

### Features

- **studio:** constraints and indexes section in the DocType builder
- **print:** after_pdf hook - apps post-process a document's PDF
- **doctype:** composite unique constraints (unique_together)

### Fixes

- **doctype:** saving a DocType announces the change to other open forms
- **fixtures:** an empty child table in a fixture no longer re-saves the record on every migrate
- **schema:** refuse an index on a plain json column on PostgreSQL
- **schema:** a string column follows its max_length
- **schema:** review fixes - plain TIME size, _seen and system-column names in indexes, source length on existing sites
- **schema:** review fixes - no text-to-text cast, TEXT shortening, REAL and MySQL integer conversion
- **schema:** check every index of a DocType against the backend's key limits
- **schema:** duplicate preflight compares a retyped column in its new type
- **studio-constraints:** review fixes - names with commas, non-finite values, collapsed entries, fieldname clashes
- **doctype:** unique_together review fixes - index names keep the table, MySQL empty text, retyped columns
- **print:** check each after_pdf result before the next hook sees it
- **print:** import grunt.hooks directly, not via the facade
- **unique_together:** review fixes - unambiguous index names, child-table errors, retyped columns, MySQL key limits
- **unique_together:** MySQL duplicate check counts '', schema read on its own connection
- **registry:** keep every registry a proxy patch is set on
- **migrations:** bind timestamps through UtcDateTime
- **registry:** undo a proxy patch on the registry it was set on
- **db:** review fixes - in-memory test URL, worker write intent in email tests

### Dependencies

- bump jdx/mise-action from 5.6.0 to 5.6.2
- bump peter-evans/create-pull-request from 8.1.3 to 8.1.4
- update dependencies

### Other

- share the default CSP fixture with app suites, time out a hung pytest job
- **unique_together:** read indexes as the schema sync does
- Annotate context managers as Generator / AsyncGenerator
- Tests: SQLite test engine set up as a site's, with explicit BEGIN (#504)

### Database migrations

- `0034_change_suggestion_source_length`

## v0.31.0 - 2026-12-21

### Features

- **reports:** computed columns in List reports
- **scripting:** base64, hashlib and hmac facades in the script sandbox
- **reports:** send time, weekday and day of month for scheduled reports
- **security:** configurable Content-Security-Policy (#479)
- **metadata:** secret flag on fields; core secrets flagged (#462)
- **scripting:** let an API Server Script open to website users
- **auth:** website users reach only methods marked portal=True
- **fixtures:** export a file per record into a folder per entry
- **scripts:** on_change receives the new and the old value

### Fixes

- **release:** count a release tagged on its merge into master
- **reports:** one send per slot, slots as UTC instants, back off after failures
- review of the UX batch (#497)
- **secrets:** address review of the secret flag (#495)
- **setup:** keep an existing .env private too
- **desk:** keep the current workspace in preview, search and table-widget links (#493)
- **fixtures:** upsert reports the update's own error (#460)
- **auth:** a restored user without an MFA secret has MFA off
- **trash:** leave secrets out of deleted-document snapshots (#462)
- **auth:** refuse another account's reset link; keep site .env private
- **site:** read the pepper per site, check site keys at startup
- **site:** sign with each site's own SECRET_KEY
- **auth:** address pepper review - no public pepper, guarded rehash, restore
- **auth:** cut a password to 72 bytes when checking a pre-bcrypt-5 hash
- **auth:** hash passwords of any length, keyed with a per-site pepper
- **reports:** skip a __child_of filter on a field the viewer can't see
- **fixtures:** review fixes for per-record export
- **query:** a filter on an unknown field is a 422, not dropped
- review follow-ups - recoverable log reopen, system-column index declarations
- lock-only startup retries, amp; repair before coercion, server-owned request
- **logging:** rotate log files shared by several processes safely
- **api:** drop unknown query params, 422 for unknown body params
- **startup:** retry a site that fails to come up, then fail the boot
- **permissions:** keep read-only fields a form sends back stale
- **permissions:** change suggestions to hidden fields are not readable (#435)
- **fixtures:** loop variable no longer shadows dataclasses.field

### Performance

- **schema:** index the retention date field of log DocTypes

### Dependencies

- css-what 8.1.0 under css-select 5 (dependabot #118)
- update dependencies
- bump astral-sh/setup-uv from 10.3.3 to 10.4.2
- bump jdx/mise-action from 5.3.0 to 5.6.0
- bump actions/create-github-app-token from 2 to 3

### Other

- add Grunt logo to README
- **reports:** build computed columns from node attributes
- serve the default CSP in tests so Postgres runs do not hang
- **db:** one shared GruntDB instance instead of per-module _db
- **tasks:** import task modules once through functools.cache, not a global flag
- **document:** a secret Table is left out of the portable JSON
- UX batch: @me filter, exact id first in search, email account check, job retry
- **document:** one portable document JSON for fixtures, records and the trash (#463)
- **i18n:** refresh catalogs
- drop a module-wide asyncio mark that warned on a sync test

### Database migrations

- `0033_trash_without_secrets`

## v0.30.0 - 2026-12-10

### Breaking changes

- **hooks:** read hooks fail closed (#437)
- **desk:** call() sends each method with its declared verb (#441)
- **api:** HTTP verbs for whitelisted methods (#441)

### Features

- **desk:** system banners, read-only saves in maintenance mode (#440)
- **cli:** grunt maintenance on|off|status (#440)
- **maintenance:** SystemAnnouncement, status API and realtime notice (#440)
- **maintenance:** pause the scheduler, worker tasks and the outbox (#440)
- **maintenance:** site flag file and the database write guard, 503 MAINTENANCE (#440)
- **integrations:** change suggestions readable with their document (#431)
- change suggestions from integrations
- **apps:** refuse DocType name conflicts on install and migrate (#365)
- **workflow:** fields required only in a final state (#361)
- Enhance DocType and DocField metadata with new features
- **studio:** DocType playground - try a document and a list request, nothing kept (#322)
- **validation:** field rules - min length, date range, own message (#321)
- **gantt:** visible period, row grouping and month/quarter/year scale (#327)
- **dashboard:** choose the view and filters of DocType tiles (#325)
- **permissions:** contact and address access follows linked documents (#415)
- **doctypes:** ensure adopted DocTypes correctly reference their owning app
- **app_install:** filter app doctypes by app name in workspace seeding
- **manifest:** add module_names function to extract module names from manifest feat(cli): use module_names in app installation and workspace seeding fix(collection): refactor _merge_link_rows for better clarity and performance test(contacts): add tests for merging contacts and primary link handling
- **contacts:** Contact and Address linked to several documents (#336)
- **cli:** doctype scaffold --child and --create-module

### Fixes

- **security:** secrets masked on read are masked_fields too (#437)
- **maintenance:** review fixes (#440)
- **maintenance:** find a statement's first word without a regex (CodeQL py/redos)
- **desk:** keep only known theme and offered language codes in storage
- **api:** review - str | None query params, HEAD views, codemod edge cases
- **errors:** declare showFullTraceback before the immediate watcher
- **form:** offer the draft of a cached document; write pending edits when the page goes away
- **ui:** readable destructive items in context menus
- **permissions:** DocType-level access only with access_from_doctype; mask create notes
- **permissions:** masked fields unqueryable for every role; typed reads give hooks the row name
- **permissions:** masked fields can't be queried; suggestion masking fails closed
- **document:** read hooks mask get_value and aggregate results
- **integrations:** show the source by its app title
- **integrations:** review findings on suggestion access
- keep a DocType declared without fields; source only on its own workflow step
- review findings on change suggestions
- field_sources accept plain strings from hooks; pyright on tests
- **apps:** review fixes for DocType conflicts
- **sidebar:** type the row items loosely - vue-tsc 3.4 checked attrs against RouterLink
- **workflow:** review fixes for required_on_final
- **form:** dashboard items shown twice - on_load runs once per document
- **validation:** review fixes - code-point length, site-zone dates, own message for validators
- **gantt:** reload when the group field changes; no shared pagination bar
- **gantt:** bar colours by status, row grouping in the toolbar, no repeated labels
- **documents:** review fixes for the bulk delete pipeline
- **documents:** bulk delete runs every document through the delete pipeline (#416)
- **typegen:** a lazy import is no re-export
- **contacts:** review fixes for linked contacts and addresses
- **document:** rename and merge repoint DynamicLink references
- **ci:** tag the merge that brought the release into master

### Dependencies

- update dependencies
- update dependencies

### Other

- **richtext:** destroy editors after each file embed test
- **maintenance:** guide and Ukrainian translations (#440)
- **form:** onceLoaded runs once on the watched path too

## v0.29.1 - 2026-12-03

### Fixes

- **auth:** write ApiKey.last_used_at at most once a minute
- review - SQLite branch on the Dialect, cache only a current snapshot
- **db:** cached reads on SQLite in the request's session, not a second connection

## v0.29.0 - 2026-12-03

### Breaking changes

- **db:** cached document reads - Cls.get_cached, grunt.get_cached_doc (#328)
- drop the DOCX print export (#302)

### Features

- **cli:** grunt db backup --wait for a running backup to finish
- **cli:** show the progress and version changes of long commands (#324)
- **email:** email templates bound to a DocType (#344)

### Fixes

- review - cached reads past the request snapshot, every write drops the caches
- review - progress units, stages and the pool contention test
- **redis:** queue a burst for the shared pool instead of failing
- **search:** lock file readable by the owner only
- **search:** fill the FTS5 index in the background, not before the port opens
- drop the deprecated Result.tuples() - a Row unpacks as a tuple
- register EmailTemplate.reference_doctype as naming a DocType (#344)

### Dependencies

- update import for metadata distributions to use importlib.metadata

### Other

- **user-id:** #357 complete — v0.28.0 released, apps merged, dev2 migrated

## v0.28.0 - 2026-12-02

### Breaking changes

- **user-id:** notification digest and API key roles by id; id naming in core (#357) (#398)
- **auth:** stable user id separate from email (#357) (#394)

### Features

- **automation:** wait step and trial run (#313) (#391)

### Fixes

- **release:** deploy notes count any code change of the column builders (#393)
- **release:** deploy notes ask for grunt migrate when table definitions change (#388)

### Other

- **user-id:** stage 0-5 merged; stage 6 progress and release order (#357) (#397)
- pyright clean over tests; drop the dead bootstrap_site.py (#392)
- reusable workflow for app tests (#390)

### Database migrations

- `0031_stable_user_ids`
- `0032_user_email_case`

## v0.27.2 - 2026-12-01

### Fixes

- review of #386
- server scripts can refuse a write, select options, date-job claims, import dry run (#376, #377, #382, #383)

## v0.27.1 - 2026-11-30

### Fixes

- **formula:** keep field order in a cycle, read names by scope (#384)
- automation conditions on timed triggers, chained virtual formulas in lists (#381)

### Other

- patch _git_config by path (CodeQL 1148, 1149) (#380)

## v0.27.0 - 2026-11-30

### Features

- **automation:** trigger -> condition -> chain of steps (FRAPPE_GAP #27)
- enhance CSV importer to support dynamic delimiter detection and encoding handling
- **scripting:** per-user rate limit for API server scripts
- **webhook:** method, URL template and body template for outgoing webhooks
- **test:** run apps' frontend specs on the framework's vitest
- **app-create:** implement CLI commands to add app parts (frontend, API, file sources) and enhance DocType scaffolding with field definitions
- **app-create:** enhance app creation with CLI flags for title, description, author, email, icon, dependencies, and required Grunt version
- **file-sources:** implement file source integration for apps, including scanner support

### Fixes

- review of #378
- **list:** compute only the requested virtual fields, with their inputs
- **calendar:** drag only events the user may reschedule (#326)
- **notification:** implement the value_change event (#316)
- **scripting:** save_doc/delete_doc go through the document pipeline (#315)
- **codemod:** enhance import cycle detection to include top-level packages
- **backup:** copy SQLite in one step so concurrent writes don't restart it
- **codemod:** no import cycle between files of one run
- **data-import:** escape formulas in the failed rows XLSX
- **webhook:** ensure template runtime errors do not roll back document writes
- **workspaces:** implement drop_app_menus to remove menus for apps switching to extends
- **boilerplate:** update pyproject.toml structure for versioning and fallback options
- **frontend:** scan apps' desk files for Tailwind classes
- **FRAPPE_GAP_PLAN:** update status for raw printing and clarify conditions for label printer integration

### Dependencies

- update dependencies

### Other

- update documentation for clarity and consistency
- move the ideas backlog to GitHub issues
- **codemod:** add test for import cycle detection across packages
- **cli:** enhance exit code handling and add tests for signal deaths and missing vitest

## v0.26.0 - 2026-11-29

### Features

- **storage:** quick upload in fields and the form's «Files» dialog

### Fixes

- **storage:** review fixes for quick upload and the «Files» dialog
- review of #301 - return path, failed reload, draft banner, timeline
- **auth:** enhance reloadAt function to handle same-origin paths and reload behavior fix(sidebar): ensure comments are removed from timeline after deletion test(auth): add tests for reloadAt function and its behavior with URL fragments refactor(api): clarify comments regarding virtual fields in get_list method

### Other

- **dialog:** add test for detach during loading and retry handling

## v0.25.0 - 2026-11-27

### Features

- **AppSidebar:** add tileStyle function for dynamic tile styling
- **auth:** impersonation stays on the current page
- **filters:** standard saved filters shipped by apps
- **dashboard:** list widget sort, row limit and date field
- **activity:** document timeline and form refresh live
- **calendar:** colour events by status_indicators

### Fixes

- **form:** the first loaded copy always fills the form
- update result type for list_pages, list_api_keys, and list_pending_users to any[]
- **meta:** handle virtual DocType owner and modified_by in sidebar
- **formula:** a field a new document left out reads as None
- **assignment:** unassign by rule sets status Cancelled
- **activity:** _owner_of as an if chain with an explicit return
- **activity:** return from each case of _owner_of
- **saved-filters:** refuse a filter shared with roles but no roles
- **activity:** address review of live timeline refresh
- **datetime:** show a bare date as that day in any timezone
- **document:** write an absent unique field of a child row as NULL
- **fields:** a unique field stores an empty value as NULL

### Other

- Update FRAPPE_GAP_PLAN.md and IDEAS.md; add USER_NEEDS_REPORT.md
- **meta:** typed rows in the sidebar, no .get on documents
- **activity:** live timeline events read fields as attributes

### Database migrations

- `0030_todo_cancelled_status`

## v0.24.0 - 2026-11-26

### Features

- **filters:** relative dates (today, today-30) in date filters

### Fixes

- **filters:** resolve relative days by field type, in one place
- "Today" date defaults on the server, unique on a column added by the same migrate (#288)

## v0.23.0 - 2026-11-25

### Features

- **cli:** grunt codemod typed-rows

### Fixes

- **codemod:** review - conflicting retypes, cross-package cycles, round limit
- **codemod:** typed-rows for apps
- **document:** class list reads apply list rules

### Other

- core reads by class (codemod typed-rows)
- **typed-rows:** step 6 - codemod typed-rows
- **release:** reusable release workflow for app repositories

## v0.22.0 - 2026-11-25

### Breaking changes

- **document:** child rows as child controller documents

### Features

- **codegen:** list[ChildCls] in types blocks

### Fixes

- **document:** review of typed child tables
- **document:** child rows by parent DocType and field
- **codegen:** a bare typing.Any import even next to an aliased or multi-line one
- **codemod:** attr-access keeps .get on a possible partial row; docs from #271 review
- **document:** review of v0.21.0 - input_data on factory documents, safe codemod, docs

### Other

- **typed-rows:** typed child tables (#278), child rows fix (#279)
- **doctypes:** typed child tables in core controllers
- **typed-rows:** step 5 done (#275-#277)
- **doctypes:** type blocks for core controllers (2/3)
- **doctypes:** type blocks for core controllers (3/3)
- **doctypes:** type blocks for core controllers (1/3), JSON fields typed Any
- **typed-rows:** v0.21.0 released, second review round in #273
- **typed-rows:** steps 3-4 done, app first pass merged, journal 25.11

## v0.21.0 - 2026-11-24

### Breaking changes

- **document:** drop Document.user - the session user is grunt.session_user()
- **db:** no get_values, get_value("*") or get_single
- **document:** read by the controller class - one way per action
- **document:** strict attribute access
- **document:** typed reads by controller class

### Fixes

- **document:** keep input_data a controller attribute
- **document:** system fields of a partial row are checked like any other field
- **document:** no ineffectual statements in typed-read overloads, autoescape in the test

### Other

- autoescape in the Jinja environments of the attribute tests

## v0.20.0 - 2026-11-24

### Breaking changes

- **cli:** drop ui update, release --deps and app deps --upgrade

### Dependencies

- tool versions for a repository without mise.toml (#263)
- pin actions, fail on a failed uv lock, keep bounds satisfiable

### Other

- weekly dependency update workflow

## v0.19.0 - 2026-11-23

### Features

- **cli:** grunt codemod attr-access; doc["field"] -> doc.field in core (part 1)
- **document:** controllers as typed constructors - Order(title=...), await Order.create(...)
- **document:** documents and rows as AttrDict - doc.status instead of doc["status"]

### Fixes

- **release:** skip commits of a squash-merged release in the next changelog
- **document:** review of #257 - registered controller with an explicit doctype, required tables, scaffold types, nested AttrDict
- **codeql:** no PEP 695 name in Document.create's body; AttrDict on a plain dict base at run time
- **assignment:** AssignmentLog.create -> record - Document.create is the typed constructor now
- **release:** publish a tagged but unreleased version; strict squash suffix
- **release:** tag a squash-merged release commit; ask for a merge commit

### Other

- doc["field"] -> doc.field in core (part 2)

## v0.18.0 - 2026-11-23

### Features

- **document:** optimistic locking on save - a stale copy gets 409 instead of overwriting
- **release:** --deps - lock files within ranges, merged once CI is green
- **print:** standard print follows the form layout, values formatted on the server
- **release:** automate releases - commit, PR and tag from CI
- **storage:** DocType.force_private_attachments - files of a DocType always private
- **notifications:** user notification preferences, digest and auto-follow
- **naming:** Document Naming Rule, field tokens, naming_series and series counter
- Implement prepared reports functionality

### Fixes

- **release:** cut a commit subject that swallowed its body; drop unused _db
- **document:** ignore_permissions wrapper without PEP 695 names inside - CodeQL reads them as unbound
- **document:** keep the guard on the format fallback retry; Reload resets the form
- **release:** --deps raises exact pins and 0.x ranges to the newest minor
- **release:** --deps waits for settled CI and reuses an open PR
- **storage:** review fixes for force_private_attachments
- **notifications:** review fixes for notification preferences
- **richtext:** embed YouTube links that mention youtu.be
- **reports:** review fixes for prepared reports and the SQL timeout

### Dependencies

- weekly Dependabot PRs for major versions

### Other

- **permissions:** ignore_permissions on documents.*, fewer system_context blocks
- --deps also raises exact pins and 0.x ranges
- major versions come from Dependabot
- **richtext:** destroy editors in youtube spec
- **naming:** import grunt.naming.service one way (CodeQL py/import-and-import-from)

### Database migrations

- `0029_notification_preference`

## v0.17.0 - 2026-11-20

### Features

- **email:** queue priority, send-after, retries and unsubscribe
- **email:** OAuth sign-in for Gmail / Microsoft 365 through ConnectedApp
- **email:** incoming mail -> documents, letters from a document, mailbox extras
- **groups:** share with a group, assign to a group, @mention a group
- **groups:** UserGroup for notifications and assignment rules
- Introduce Role Profiles and enhance User role management
- **auth:** enhance role management with home page and site-only features
- **menu:** show only the apps and sidebar items the user may open

### Fixes

- second review of #235 - mention search, group names, empty recipients
- review of #235 - manager by email, ] in group names, mention position
- review of #234 - role cache, profile roles, sidebar pages, paths
- keep ?redirect= paths in the router; import TOTP from pyotp.totp

### Other

- **tests:** wrap a long assert in test_connected_app_oauth
- Refactor code structure for improved readability and maintainability

## v0.16.0 - 2026-11-19

### Features

- **notification:** attachments and sender, set a field after, minutes before/after, webhook channel
- **auth:** sign-in policy - password expiry, sessions per user, hours and IPs per user, SSO only
- **assignment:** round robin, load balancing, by field; priority, close/unassign
- **list:** "Save as default for all"; recent documents on the server
- **list:** saved filters on the server, shared with roles or everyone
- **list:** the user's list settings on the server (UserViewSettings)
- **fields:** precision and the site's rounding method
- **fields:** read_only_depends_on, and mandatory_depends_on that works
- **fields:** no_copy and set_only_once; DocType allow_duplicate

### Fixes

- **auth:** review of #229 - one-use password-change challenge, SSO recheck, session race, sign-in page
- **dates:** the week starts on the language's first day

### Other

- **deps:** bump astral-sh/setup-uv from 7.6.0 to 10.3.3
- **i18n:** catalogs for the list settings after the rebase onto #226

## v0.15.0 - 2026-11-18

### Features

- **workflow:** "Awaiting me" - documents the user can move on now, in My work
- **workflow:** no self-approval, confirmation, state message, on_transition scripts

### Fixes

- **workflow:** review of #217 - NULL on old rows, masked owner, script headlines

### Other

- FRAPPE_GAP statuses for done items; merge the translation catalogs

## v0.14.1 - 2026-11-18

### Fixes

- **frontend:** close the JS CodeQL alerts left on master; OAuth sign-in fragment

## v0.14.0 - 2026-11-18

### Features

- **api:** document names may contain `/` (#205)
- **scripting:** client scripts may export their hooks (#203)

### Fixes

- **api-keys:** remove support for bare SHA-256 keys; update related messages and tests
- **errors:** debug responses point to the ErrorLog instead of carrying the traceback
- **quality:** close the two alerts from review fixes; code-scanning plan steps 3-4 done

### Other

- **code-scanning:** deferred alerts closed by code, develop down to #1126
- **errors:** take the ValidationError from pytest.raises (CodeQL #1129)
- rewrite the code CodeQL misreads (match captures, PEP 695, Jinja `%`)
- **code-scanning:** step 5 - CodeQL ratchet ruleset on develop and master
- close CodeQL step 4 notes in the core (#202)

## v0.13.0 - 2026-11-18

### Fixes

- **quality:** close CodeQL step 2 alerts in backups, storage, exporter, DocumentList (#199)
- **security:** enhance permissions and error handling in workflows and components (#198)
- **calendar:** load only the visible grid and honour list filters (#197)

### Other

- close CodeQL step 3 alerts in the test suite (#201)
- **code-scanning:** plan for zero CodeQL alerts, steps 1-2 done (#200)
- **ideas:** 6.21 done — backup before migrations in grunt update/upgrade (#196)

## v0.12.0 - 2026-11-18

### Features

- **health:** list API keys still in the old format (#192)

### Fixes

- **permissions:** no subquery into a DocType without a table (#193)

## v0.11.0 - 2026-11-18

### Features

- **permissions:** grunt.sudo(reason) - elevation with a reason, in the Access Log (#189)

### Fixes

- **auth:** store API keys with scrypt; rehash old keys on first use (#188)

## v0.10.0 - 2026-11-18

### Features

- **permissions:** API keys narrowed to some of the user's roles, or read only (#185)
- **permissions:** row condition builder for permission rules (#183)

### Fixes

- **ui:** table cells show MultiSelect labels; a DocType form's title in the user's language (#184)

## v0.9.0 - 2026-11-17

### Features

- **permissions:** site layer over the app's rules; app files only in developer mode (#180)
- **permissions:** warnings on the DocType and Role forms (#179)

## v0.8.0 - 2026-11-17

### Features

- **permissions:** Access Log - who took data out and when (#176)
- **permissions:** Permission Log - who changed access and when (#175)
- **permissions:** "Check access" - why a user may or may not act on a document (#174)

## v0.7.0 - 2026-11-17

### Breaking changes

- **permissions:** drop User Permissions - scoped roles replace them (#171)

### Database migrations

- `0028_drop_user_permissions`

## v0.6.0 - 2026-11-17

### Features

- **permissions:** share with a user, a role or everyone, until a date, with resharing

### Fixes

- **metadata:** read inherit_permission_from as access_from (#166)
- **permissions:** no shares for guests, role "All" means everyone

### Performance

- **permissions:** cache child parents, narrow followed access to filtered DocTypes (#167)

### Other

- backup ideas for grunt update (IDEAS 6.21, 6.22); permissions plan 5b done (#168)
- **permissions:** access_from - one rule for child rows and rows about a document (#165)

### Database migrations

- `0027_access_from`

## v0.5.0 - 2026-11-16

### Features

- **richtext:** file preview block - PDF, Word, Excel, PowerPoint in the text
- **permissions:** migrate User Permissions to scoped roles
- **permissions:** scoped roles - a role held within a record

### Fixes

- **permissions:** 0026 moves only exact scopes and never widens access

### Database migrations

- `0026_user_permissions_to_scopes`

## v0.4.0 - 2026-11-13

### Features

- **permissions:** a rule names a role that exists
- **permissions:** no role-name bypass in actions, workflow, menus and pages
- **permissions:** permissions instead of role names
- **permissions:** check new values on write, role permission matrix
- **workflow:** transition notifications through Notification rules
- **notification:** code events through standard Notification rules
- **notification:** recipient and channel tables, Jinja templates
- **notification:** channels and the NotificationDelivery log

### Fixes

- **permissions:** review of the matrix, reset to standard and report rights
- **permissions:** permissions in the sign-in payload; Role test without export
- **notification:** review of code events - savepoints, full docs, app hooks
- **notification:** skip inactive accounts, load DocType for links, refuse downgrades
- **db:** dialect-aware index drop and resumable column rename in rename_doctype

### Other

- **deps:** upgrade npm and Python packages
- **deps-dev:** bump @hono/node-server
- **notification:** rename NotificationRule → Notification, Notification → NotificationLog

### Database migrations

- `0022_notification_rename`
- `0023_notification_rows`
- `0024_workflow_notifications`
- `0025_role_permissions`

## v0.3.0 - 2026-11-11

### Breaking changes

- **permissions:** refuse the old permission flags (#141)
- **permissions:** permission rows grant a list of actions (#139)
- **imports:** auth services leave the User controller's re-exports (#134)
- **imports:** document HTTP methods move from Document to grunt.api.v1.document (#133)

### Features

- update permissions plan with validation results and refactor skill documentation
- update IMPORT_CYCLES_PLAN and add FRAPPE_GAP_PLAN for functionality gaps
- **permissions:** read-only fields per role (#142)
- **permissions:** enforce export, import, print, share and report (#140)
- **scheduler:** log only failures of jobs that fire more often than hourly (#115)
- **versions:** no_history fields and max_versions per document (#114)
- **website:** serve an app's www pages at the root of its own domain (#109)
- **sla:** the document's deadlines in its form sidebar (#112)
- **onboarding:** tours of a list, not only of a form (#111)
- **website:** page views in the core - view_count, beacon, Redis batches (#110)

### Fixes

- **permissions:** close every path to a field hidden from the user (#119)
- **permissions:** one predicate decides lists and single documents (#118)
- **dependencies:** update pypdfium2 to version 5.15.2 (#117)
- **deps:** sync package-lock.json with package.json, inline @unovis in vitest (#116)
- **query:** order_by takes "field asc|desc" and rejects unknown fields (#108)
- **permissions:** no cache for role checks - answers never outlive their rows (#104)

### Performance

- **db:** implicit indexes, SQLite tuning and nightly maintenance (#113)

### Other

- empty only the tables a test wrote to (#143)
- count parent-package imports, empty re-export __init__ files (step 10) (#138)
- untangle the remaining import cycles (step 8) (#137)
- **imports:** the core no longer imports the grunt facade at all (#136)
- **imports:** the core stops going through the grunt facade (#135)
- **imports:** the write pipeline reaches workflow, webhooks and the rest through extension points (#132)
- **imports:** services call the document API and grunt.local instead of the facade (#131)
- **imports:** document CRUD moves into the document layer; the event bus loses its subsystems (#130)
- **imports:** services under the document layer stop reaching the facade for low-level calls (#129)
- **imports:** document.base and its registry stop importing each other (#128)
- **imports:** the document layer stops reaching the facade for low-level calls (#127)
- **imports:** the data layer and permissions leave import cycles (#126)
- **imports:** permissions untangle their own cycle; query.run reads without permissions (#125)
- **imports:** the metadata layer leaves import cycles (#124)
- **imports:** the context layer leaves import cycles (#123)
- **permissions:** below the auth layer a user is their email (#122)
- **roles:** roles by email, User.has_role, grunt.get_user on the facade (#121)
- **imports:** import-cycle ratchet and the first small cycles (#120)
- Refactor code structure for improved readability and maintainability
- drop on-demand Claude workflow (#107)
- CodeQL scanning and on-demand Claude review (#106)
- check PR titles in CI, minimatch 11, DB layers plan done (#105)

### Database migrations

- `0020_version_history_limits`
- `0021_permission_actions`

## v0.2.0 - 2026-11-08

### Highlights

- **Database layers:** a query AST (`grunt.query`), SQLite / PostgreSQL / MySQL dialects, the `Store` protocol (`SqlStore`, `VirtualStore`), and `DocType.storage` (`"sql"` | `"virtual"`) in place of `is_virtual`.
- **After commit:** `on_commit`, `grunt.enqueue`, and the `grunt_core_outbox` outbox. Webhooks and push notifications are delivered by the worker, with retries.
- **Schema:** changes are planned (diff), checked and applied through the dialect. A SQLite table is rebuilt (column type change) only by `grunt migrate`. Stale indexes are dropped. `grunt migrate --dry-run` shows the plan and changes nothing.
- Global search (FTS, `in_global_search`), app extensions, Studio properties, onboarding, StorageRemote, web push.

**Breaking (pre-1.0):** `is_virtual` becomes `storage: "virtual"`. The old query and virtual document APIs are removed.

**Upgrade:** `grunt migrate --dry-run --site <site>`, then `grunt migrate` (Alembic `0011`–`0019`, the `grunt_core_outbox` table, stale indexes dropped). Then restart web **and** worker: the worker delivers the outbox.

### Features

- **schema:** plan schema changes with diff, apply them through the dialect
- implement outbox pattern for notifications and real-time updates after commit
- **outbox:** implement outbox pattern for webhook delivery and side effects
- **store:** enhance support for SQL capabilities across various modules
- **reports:** implement report source handling for linked fields and row-level permissions
- **dialects:** enhance integrity violation handling and index management for MySQL and PostgreSQL
- **dialects:** enhance connect_args for UTC sessions and add exact comparison method feat(tests): add performance test for wildcard matching and cursor sorting by name refactor(in_memory): replace regex with linear wildcard matching for LIKE filters
- **tests:** implement TestSchema for efficient test database management
- **postgresql:** enhance libpq parameter handling and improve integrity error reporting
- **errors:** enhance integrity error handling across database dialects
- **search:** implement in_global_search flag for document types and enhance search indexing logic
- **search:** Enhance global search functionality with improved term matching and FTS support
- **api:** enhance document handling in methods and add tests for controller serialization
- **api:** define common result shapes and enhance type annotations for whitelisted methods
- **api:** enhance module discovery for @whitelist methods and improve import handling
- introduce TypeScript type generation for grunt.call methods
- **executor:** refactor actions parameter to use noActions function for better clarity feat(jsconfig): update paths configuration for improved module resolution feat(types): enhance global types by importing from core scripting types and removing deprecated definitions
- **executor:** refactor createGruntProxy to use GruntProxy methods and simplify callback handling feat(formDashboard): enhance clear_section logic and streamline state management feat(types): add has_tours property and start_tour method to FormProxy interface
- **filters:** rename _expand_child_of_filters to expand_child_of_filters and update references
- **filterOps:** refactor filter operations and introduce new filter key utilities
- **doctype:** add icon_field to DocTypeMapView for lucide icon support
- **types:** add new type definitions for dashboard, document, field, list, notification, report, and user
- **global_form:** add shortcut for duplicate action in form
- **registry:** prefer ambient session in _load_lazy to avoid partial registry issues
- **preview:** implement draft preview functionality for unpublished pages
- **sidebar:** enhance sidebar functionality with properties and sections support
- **tree-select:** introduce TreeSelect and TreeSelectNode components with multi-select functionality
- **i18n:** refactor shared context handling and improve metadata translation logic
- **i18n:** enhance translation handling and add system health messages
- **FileExplorer:** add open state to navigation rows for better UI interaction
- **health:** update stray_venvs_row message to include pyproject.toml configuration feat(boilerplate): add uv tool configuration to prevent .venv creation in app directories
- **columns:** add system audit fields for user tracking in list components
- **workflow:** implement state field handling in document copy and lifecycle management
- **dependencies:** update @lucide/vue to version 1.66.0 and cn to version 0.5.2; update shiki to version 4.6.0 refactor(fields): remove unused NumberFieldDecrement and NumberFieldIncrement components from various fields refactor(tests): update Duration and NumberFields tests to reflect changes in input handling
- **references:** enhance file claiming logic to include user's unattached library files
- **dependencies:** update @lucide/vue to version 1.65.0 and cn to version 0.5.1
- **bulk-operations:** enhance bulk delete functionality to remove child rows and update related tests
- **date-handling:** introduce IsoDate type and update date handling in filters and metadata
- **rate-limit:** enhance path limit functionality with prefix support and add related tests
- **multilink:** implement MultiLink filter functionality and related tests
- **task-tracker:** enhance task reconciliation and add notification for finished tasks
- enhance responsive design and layout adjustments across multiple components
- **auth:** implement user API endpoints for registration, login, MFA, and user management
- Add new DocType controllers and enhance existing ones
- Enhance permissions handling in DocType and related components for improved synchronization and integrity
- Update status configuration in SKILL.md to use status_field and status_indicators for improved clarity and functionality
- Update @lucide/vue to version 1.63.0 and refactor EmptyDescription and SidebarProvider components for improved prop handling
- Implement properties and customization in Studio for DocTypes
- Enhance app extension functionality and uninstall process, ensuring proper removal of shipped records and dashboard integration
- Implement adoption of DocTypes from dependent apps, ensuring table and rows are retained
- Implement menu contribution system for apps extending other apps
- add default sort key and order to list and gallery components
- enhance db migration process with improved error handling and logging
- update Link component to synchronize input model with ComboboxInput
- add support for inline file streaming in get_content method
- add test to ensure same-named DocType from another module is not overwritten
- implement register_installed_app_doctypes for syncing app DocTypes from JSON
- enhance FormDashboard with graph series toggling and currency formatting
- implement bulk action dialogs for list management and update UI components
- **updates:** add OS update monitoring and reporting functionality
- refactor system health report to enhance functionality and performance
- **ListCell:** add ListCell component for file attachment display
- **rate_limit:** add per-IP rate limits for specific paths in hooks
- **pdf:** add PDF engine check and error handling for Playwright installation
- **dialogs:** add support for component dialogs with props
- enhance ListToolbarControls with dialog for column settings and add localization for new strings
- implement newDesignerField function for consistent field creation and set default in_filter to true
- add PropertySection components for various field types and update manifests
- update field manifests to include new properties and improve structure
- enhance field manifests with list_inline property and improve field type handling
- add quick_filter property to field manifests and update quick filter logic
- add HTML exporter for list view with grouping and filtering
- Revise sections and sidebar items in grunt_workspace.json for improved organization and clarity
- Enhance code splitting in Vite configuration for improved vendor chunk management
- Implement column width management in builder layout and update related components
- Add support for additional allowed file types in system settings and enhance file type validation
- Add byte formatting functionality and update File DocType to support byte size representation
- Implement file detachment for replaced documents and add tests for functionality
- Add sync property to grunt_home_page fixture for improved data consistency
- Enhance performance monitoring with client error handling and pipeline timing
- Add pagination support to useListRouteSync and useListSearch for improved navigation
- Implement Redis-based cache invalidation and shared state across workers
- implement ScheduledJobLog for tracking scheduled job executions and middleware integration
- add image compression feature for uploaded files
- add User DocType with client script and controller implementation
- implement background task progress tracking and cancellation functionality
- implement backup locking mechanism to prevent concurrent backups and add disk space checks
- add field shake animation and integrate FormViewInfo component for document view tracking
- add withAsOfDateFilter function to manage as-of date filters in quick filters; update tests and components for integration
- refactor FormRenderer to improve tab handling and field visibility; add support for async components
- enhance SystemHealthReport indicators and hide unnecessary fields
- add DialogTableField component and integrate it into GruntDialog
- refactor AppSidebar and Sidebar components for improved structure and readability; add SidebarUser component for user display
- remove ShortcutKbd component and replace with inline Kbd and KbdGroup for shortcut display
- rename _zstd_options to zstd_options and update references; add _archive_app function for app packaging
- update _run_python to use the interpreter's venv for ruff commands
- add translation for "no release found" and implement release age check in mise self-update
- update command instructions to include --upgrade-packages option for lock file updates
- enhance offline capabilities with new OfflineIndicator and AppToaster components
- add refresh button prop to FileExplorer and update related components
- update service worker caching strategy and versioning
- implement login redirect functionality with session storage handling
- add category grouping and tab navigation to Icon picker component
- pass document URL through notification service and workflow notifications
- add explorer view support and update dependencies
- add FormDashboard component and core scripting module for document views
- **FileExplorer:** enhance keyboard navigation and selection features
- Add sidebar style configuration and workspace sections
- enhance BlockHandle and FileExplorer components with improved UI elements and navigation
- implement NumberField component and refactor numeric input fields for improved functionality and localization support
- implement Drawer component and replace Sheet in MobileBottomNav for improved mobile navigation
- enhance CommandPalette with keyboard navigation and add unit tests
- implement native shadcn UI components and improve styling across the application
- enhance GruntDialog and ListTreePanel components with button variants and improved structure
- enhance Node.js tool runner and add registry style validation
- enhance Login component with improved field structure and alert handling
- integrate vue-input-otp for OTP input handling
- update favicon and manifest references, remove unused files
- add FormTour and FormTourStep doctypes for guided tours in forms
- **i18n:** enhance translation capabilities for onboarding modules
- add app removal functionality with archiving and dependency checks
- enhance user identification in push notifications by including email in subscription filters
- implement web push notification functionality and add corresponding tests
- add core action merging functionality and corresponding unit tests
- implement web push notification test action and enhance related functionality
- add file deletion restrictions and corresponding error messages in the File doctype
- implement account disablement handling in login process and add corresponding tests
- enhance BackgroundWorker functionality with current tasks tracking and improved task info retrieval
- update BackgroundWorker documentation and improve consumer status handling
- enhance backend and worker task execution with improved sync handling
- update Ukrainian translations and enhance process handling in updates
- add Ukrainian translations and implement old runtimes functionality in updates
- add tests for CLI command execution and path handling
- enhance connection testing with unique probe names and improved error handling
- update dependencies to latest versions for improved performance and compatibility
- enhance app dependency management with upgrade and outdated options
- add health report updates functionality and implement rclone installation
- remove sequence field from widget definitions in grunt_home_page fixture
- enhance dashboard widgets functionality and improve data handling
- implement masonry grid layout for widgets in AppHome and AppPage
- remove unused Dashboard-related DocTypes and endpoints, consolidate widget data handling
- **donut:** enhance legend labels to display value and percentage
- **dashboard:** enhance widget period functionality and add period switcher
- add ModuleOnboarding and related onboarding functionality
- **sidebar:** implement dynamic sidebar sections with permissions and hooks
- **reactions:** implement emoji reactions for comments with toggle functionality
- **profiler:** enable SQL profiler with role-based access and configuration
- **activity:** enhance activity entries with document titles and user names
- **dashboard:** implement dashboard switching and visibility based on user roles
- **audit:** implement Save button blocking on row errors in Table field
- **validation:** implement child table row validation and error reporting
- **tests:** enhance error message handling in StorageRemote tests with language support
- **validation:** add async validation for child table rows in document data
- **health:** add version comparison functions for database migration checks
- **ideas:** update versioning framework through git with detailed release process and migration tracking
- **migrations:** enhance migration handling and tracking, add version recording for installed apps
- **onboarding:** add comprehensive onboarding module with checklists, setup wizard, and guided tours
- **storage:** Implement StorageRemote for external storage connections
- **auth:** implement device ID management for user sessions and sign-in history
- **ideas:** add external cloud storage integration for backups and file management
- **redis:** add consumer pruning and unregistration logic for improved resource management
- **dependencies:** implement app dependency management and cloning logic

### Fixes

- **schema:** SQLite compares column types by how it stores them (#103)
- **migrate:** --dry-run changes nothing (#102)
- **dependencies:** update @lucide/vue to version 1.68.0
- **ui:** add --yes flag to _shadcn call in ui_update for automatic confirmation
- update doctypeLabel handling for improved placeholder text in Link and FilterInput components
- improve input focus handling and derive width consistently in SidebarMenuSkeleton
- update command references for package upgrades in documentation and translations
- standardize color label spelling and update loading messages
- update height classes to use h-dvh for better mobile compatibility
- replace window.confirm with useDialog for better user experience
- improve backend down logging during startup
- **write:** ensure child rows from lifecycle hooks are stored on insert feat(tests): add test for child rows storage during insert validation
- Remove sequence from sidebar_items in workspace fixtures and update tests for ordering
- Update modified_at to store datetime object instead of ISO string and add regression test for bulk_update
- Update repository URL in README for project setup instructions

### Other

- how we work - branches, pull requests, releases (#101)
- Refactor user-related imports and enhance transaction handling
- refactor status checks for refused operations in virtual documents
- replace is_virtual flag with storage attribute in DocType
- Refactor Virtual DocTypes to use VirtualStore
- Refactor document querying and storage
- Refactor database filtering and permissions handling
- **permissions:** unify query predicates and streamline permission checks across modules
- Refactor query handling: Introduce AST for filters and unify SQL and in-memory evaluations
- **permissions:** streamline user permissions handling by removing redundant conditions
- Refactor in-memory document filtering and sorting
- **deps:** bump actions/checkout from 4 to 7
- **deps:** bump astral-sh/setup-uv from 6 to 7
- **deps:** bump actions/setup-node from 4 to 7
- **tests:** remove continue-on-error for PostgreSQL and tune settings for CI
- format query parameters for better readability in backup_remotes function
- standardize boolean values across database filters and conditions
- isolate test databases per xdist worker and bind the test site to them
- **backups:** database dump and restore move into the dialect layer
- **search:** move full-text engines and upsert into the dialect layer
- Refactor database dialect handling and improve SQL compatibility
- Refactor code structure for improved readability and maintainability
- Refactor authentication and session management
- update dependencies in package.json and pyproject.toml
- Refactor i18n handling in PO files and improve translation merging
- Enhance PO file merging and testing functionality
- Refactor code structure for improved readability and maintainability
- Refactor code structure for improved readability and maintainability
- add eslint configuration and update dependencies in package.json
- Refactor code structure for improved readability and maintainability
- Replace structlog with grunt log in hooks, install, and tasks templates
- replace utility import path for 'cn' in multiple components
- Refactor CLI commands and improve linting process
- add tests for donut and chart widgets to validate aggregation functionality
- remove allSelected state from selection management
- Implement code changes to enhance functionality and improve performance
- Refactor app manifest handling: migrate from app.json to pyproject.toml
- Refactor AppMenu and related components for improved color handling and metadata management
- update type change descriptions and improve localization messages
- simplify StorageClass and FieldTrait types in fieldRegistry
- replace DialogFieldType with FieldType in useDialog and useDocActions
- add table_inline property to field manifests and update field registry
- Refactor field types from "Text" to "Data" across multiple test files
- enhance notification handling with sound preferences and localization updates
- integrate audio notifications and remove unused components
- replace date-fns with @internationalized/date for calendar handling and improve date-related functions
- remove Playwright dependencies and update package versions
- remove unused Geist font dependency and update RichText editor styles
- update dependencies and remove unused packages
- Refactor code structure for improved readability and maintainability
- Refactor user role handling, enhance WebSocket connection management, and improve app scaffolding
- update @lucide/vue to v1.60.0 and add new dependencies (cn@0.5.0, shiki@4.5.0)
- Update package versions in package-lock.json and uv.lock for dependency management
- Clean up User DocType and improve import statements in code generation utilities
- Remove obsolete User and WebsiteMenuItem Doctypes and their associated scripts
- Update scaffold.py to improve DocType file structure handling and streamline directory management
- Update @intlify packages to version 11.4.16 for improved stability
- Update package-lock.json to reflect dependency version upgrades
- Enhance site-specific caching for milestones, notification rules, and SLAs
- remove unnecessary future annotations from widget and field files
- Refactor test files to remove unnecessary future annotations and improve readability
- replace AlertDialogAction with Button component for better dialog handling feat: add error handling for lazy route chunk loading in router
- update type hints for better clarity and consistency in backup functions
- replace fieldtype checks with trait-based methods
- Add Ukrainian translations for time units and update BackgroundJob JSON structure
- Update dependencies: fastapi to 0.143.3, pluggy to 1.7.0, py-vapid to 1.9.6, ruff to 0.17.1, and sqlalchemy to 2.1.5
- remove ListTreePanel component and related functionality
- redesign metric widget layout and improve icon resolution handling
- downgrade typescript dependency version in package.json
- update dependencies for improved performance and security
- **FormDashboard:** remove unused imports to clean up code
- Refactor Table component to use Card layout for mobile view and extract row actions into a separate component
- update dependencies and remove chart.js integration
- Refactor code structure for improved readability and maintainability
- update form sections to use Field components for better structure and accessibility
- standardize import statements and improve class handling in UI components
- update dependencies and remove unused radix-icons from Vite config
- Implement code changes to enhance functionality and improve performance
- Refactor code structure for improved readability and maintainability
- Refactor code structure for improved readability and maintainability
- Enhance linting and type checking, improve test coverage, and refactor code
- improve code formatting and ensure datetime imports in code generation
- clean up code formatting and remove unused update command
- Refactor code structure for improved readability and maintainability

### Database migrations

- `0011_drop_dashboard_doctypes`
- `0012_page_widget_row_order`
- `0013_drop_list_tree_field`
- `0014_release_replaced_files`
- `0015_merge_text_htmleditor_fieldtypes`
- `0016_allowed_file_types_setting`
- `0017_drop_system_health_child_doctypes`
- `0018_website_menu_item_link_type`
- `0019_doctype_storage`

## v0.1.0 - 2026-10-12

### Other

- Initial release
