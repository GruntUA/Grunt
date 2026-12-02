# Стабільний ідентифікатор користувача (#357) — план

Живий план. Оновлюється після кожного кроку: що зроблено, що далі, які рішення прийняті.
Новий чат з Claude починає звідси.

**Статус (2026-12-02): завершено.** Ядро — **v0.28.0** (#394 етапи 0–5, #398 дрібниці й два
приховані баги, план — #397); застосунки (етап 6) злито в master: mlt_portal#21, cms#4, esign#4,
letter#7, hromada_it#2, official_documents#2, crystal_finance#5, hrm#7 — усі з
`required_grunt >= 0.28`. dev2 мігровано (0031/0032 на всіх сайтах, повторний `--dry-run` — 0).
Лишки — у «Завершення» нижче; #357 закривається після злиття цього оновлення.

**Рішення власника (2026-12-01):** іти шляхом стабільного `user_id` (а не «зміна email з
каскадом»), попри обсяг. Правило «нижче шару auth користувач — значення» лишається, але
значенням стає **id**, а не email. Зворотну сумісність API не зберігаємо, кожне ламання —
`!` у conventional-заголовку PR.

**Рішення власника (2026-12-01, §4):** Q1 — випадковий hash (10 hex); Q2 — службові
`system` / `guest`; Q3 — API й `grunt.context` приймають id або email, зберігають id; Q4 — в
експорті/звітах ПІБ; Q5 — ~~поступово~~ замінено: усе ядро одним PR і одним мінорним випуском (01.12).

Ціль: `User.name` — випадковий незмінний id; email — звичайне унікальне поле, яке
змінюється з підтвердженням і не чіпає жодного іншого рядка в базі. Усі посилання на
користувача (owner, modified_by, Link→User, журнали) зберігають id. В інтерфейсі людина
бачить ПІБ, а не id.

---

## 1. Що перевірено (develop d0196efe, 01.12)

| Де | Факт |
|---|---|
| `User.json` | `autoname: field:email`, `email` — Data, unique; `title_field: full_name`. |
| Ідентичність у контексті | `grunt.local.session_user()` повертає `user.email`; `require_session_user()` так само. Docstring `grunt/auth/current.py`: «нижче шару auth користувач — це email і ролі». |
| JWT | `grunt/auth/service.py:75` — `"sub": user.email`; `dependencies.py:82,123` читають `sub` як email і шукають за `name`. |
| Службові користувачі | `SYSTEM_USER_EMAIL = "system@grunt.local"`, `GUEST_USER_EMAIL = "guest@grunt.local"` (`grunt/auth/constants.py`); `document/links.py:85` пише `owner="system"`. |
| Код ядра | ~100 викликів `session_user()`/`user_email()` і ~85 звертань `user.email` (без тестів); фронтенд ~23 `user.email`. 45 згадок системних email-констант. |
| Стандартні колонки | `owner` (NOT NULL), `modified_by` — `String(255)` у кожній таблиці DocType (`metadata/compiler.py:173`). |
| Link→User | 37 полів у 10 застосунках: ядро 16, lagoo 6, hromada_it 5, mlt_portal 2, translate 2, letter 2, esign/hrm/opendata/cms по 1. |
| Data-поля з користувачем (ядро) | ActivityLog.user, CommentReaction.user, DeletedDocument.deleted_by, DocFollow.user, DocLike.user, ViewLog.viewed_by, AssignmentRule.last_user, DocVersion.user, ErrorLog.user, NotificationLog.user, SharedWith.user, PreparedReport.user, OnboardingProgress.user, PushSubscription.user. |
| Data-поля з адресою (не користувач) | EmailQueue.recipient, NotificationDelivery.recipient, EmailMessage.recipients, Report.schedule_recipients — лишаються email. |
| Правила `match` | 25× `owner == user`, 16× `user == user` і ін. — працюватимуть з id без змін. **Зламаються:** 2× `manager.email == user` (→ `manager == user`). Решта (`executor.user_id == user` тощо) — порівняння з Link→User, працюють. |

Чого ще не перевірено (крок 0): літерали email у серверних скриптах, автоматизаціях,
збережених фільтрах (ListSettings, Report, PageWidget, плитки), `DocShare`/`SharedWith`,
JSON-даних DocVersion; Redis-кеші й черги з email; фронтенд-сховища (offline-черга,
presence).

---

## 2. Етапи

**Один PR на всю задачу** (рішення власника 01.12): гілка `feat/user-refs`, етапи 0–5 —
кроки в ній; етап 6 — по PR у кожному репозиторії застосунку (інші репо). Етапи 0–3 самі по
собі нічого не ламають (id ≡ email), 4 — «перемикач».

### Етап 0. Реєстр посилань на користувача — зроблено (feat/user-refs)
Зроблено: `grunt/auth/user_refs.py` (`user_references()`, `count_user_refs()`,
`unregistered_user_fields()`, списки `NAMED_USER_FIELDS` / `NOT_USER_FIELDS`), команда
`grunt users refs`, `tests/test_user_refs.py` (храповик по JSON DocType ядра). Не зроблено
з первісного переліку: пошук літералів email у скриптах/фільтрах/JSON — перенесено в етап 4
(dry-run міграції).

**Прогін на dev2 (01.12):** 607 колонок, ~1,01 млн рядків, 60 невідомих значень:
- `crystal_finance` пише `owner`/`modified_by` = `"Crystal Finance sync"` (≈340 тис. рядків:
  CrystalFinance*, PayrollEntry/Month/Kind, Absence, EmployeeJobHistory…) — не користувач.
  Етап 2/6: писати службового користувача (`system`), етап 4 — переписати на `system`.
- `"Administrator"` у PayrollMonth.modified_by; `"system"` пишуть і ядро
  (`metadata/store.py`, `notification/delivery_log.py`, `activity/trash.py`,
  `monitoring/perf.py`) поряд з `system@grunt.local` — етап 2 зводить до однієї константи.
- Залишки видалених (тестових) користувачів у ActivityLog, DocVersion, FileFolder,
  UserViewSettings, NotificationLog, letter — міграція етапу 4 має правило для «сиріт»
  (§4 Q6).
- HRM: 3 `Employee.user_id` посилаються на неіснуючих користувачів (битий Link).
- `grunt/auth/user_refs.py`: одне місце, що перелічує **всі колонки, які зберігають
  користувача**: `owner`, `modified_by` кожної таблиці, усі Link→User (з метаданих, у тому
  числі застосунків), явний список не-DocType колонок.
- Тест-храповик: Data-поле з назвою `user`/`*_by`/… у DocType без позначки → тест падає
  (щоб нові поля не з'являлися як Data з email).
- Звіт `grunt user-refs` (dry-run): які таблиці/скільки рядків/які значення не знайдено
  серед користувачів — перевірка на dev2 і копії проду.
- Пошук літералів email у скриптах/фільтрах/JSON (див. «чого не перевірено»).

### Етап 1. Data → Link→User — зроблено
Зроблено: 14 полів (ActivityLog.user … ViewLog.viewed_by) — Link→User; `NAMED_USER_FIELDS` і
вид `named` прибрано, храповик вимагає Link. Згенеровані типи не змінились; ядро 3012 тестів
зелені. Ціна: запис через конвеєр документа додає рядок DocLink (журнали, що пишуться сирим
INSERT — DocVersion, — не зачеплено).

Data-поля з користувачем (таблиця §1) стають Link→User. Значення ще email, тож це лише
метадані + `grunt migrate`. Плюс — посилання видно в реєстрі й у «Пов'язаних».

### Етап 2. Розділити «хто» і «куди писати листа»
- `session_user()` / `require_session_user()` — ідентичність (поки = name = email).
- Новий `user_email(user_id)` / `User.email` — лише там, де справді потрібна адреса
  (відправка листа, показ, пошук при вході).
- Прохід по ~185 місцях ядра: кожне класифікувати «ідентичність» чи «адреса».
  `user.email` для ідентичності → `user.name`.
- JWT: `sub` = `user.name`. Службові: `SYSTEM_USER = "system"`, `GUEST_USER = "guest"`
  (name), email — окремо.
- Вхід: пошук користувача за полем `email`, а не за `name`.

### Етап 2 — зроблено в другій сесії (01.12)
- Права за id: `get_role_rows`, `user_groups`, `holders_for`, `next_actors`/`may_act`,
  «чекає моєї дії» (`awaiting_actions`), інспектор доступу, `language_of`, автопідписка.
- Групи: `group_users()` (id) замість `group_emails()` (видалено); призначення за правилом/групі,
  згадки в коментарях (`@email` у тексті → id), SharedWith, «без відповіді» — id.
- **Сповіщення:** `deliver()` приймає id або адресу й переводить id в адресу (одна адреса —
  ключ журналу доставок, налаштувань і каналів); `resolve_recipients()` так само, актор
  виключається за адресою; `actor_email` у шаблоні — справжня адреса. In-app: адреса → обліковий
  запис, **без облікового запису дзвоника немає** (раніше рядок писався будь-кому). WebPush —
  підписки під id. `core_events` передає серверним скриптам/правилам id, не email.
- WS: presence/блокування полів — `id` ставить сервер з токена (`uid`), не клієнт.
- API: `find_user()` (id або email, Q3) — approve/reject, set_password, impersonation;
  `list_colleagues_api` і `whoami` (`UserPublic`) віддають `id`.
- `User.name`/`User.id` типізовано як `str`; `User.with_id()` — службові/тестові користувачі.
- Фронтенд: `auth.user.id` для _seen, офлайн-черги, FileExplorer, presence, timeline, sidebar;
  пікер людей віддає id; `personName/personEmail/personAvatar` за id (бандл або колеги);
  `SidebarPersonCard` — проп `user`.
- Тести: `"name": email` у створенні користувачів, `tests.support.add_users()` (адресати
  сповіщень), `my_id()` (id користувача, зареєстрованого через API), `make_user(..., name=)`.
- Лишається (не етап 2): параметр `user_email` у ~100 місцях (несе id) — перейменувати разом з
  етапом 6 (частина — API застосунків).

### Етап 3. Показ користувача в UI
- Спільний резолвер «id → ПІБ + аватар» (батч, кеш) для owner/modified_by, Link→User і
  Data-полів з етапу 1; списки, форма, таймлайн, коментарі, «хто дивиться», сповіщення,
  друк, експорт (експорт: ПІБ чи id — §4 Q4).
- Фільтри по користувачу — вибір людини, а не введення email.

### Етап 3 — зроблено (02.12)
- Сервер: `grunt/auth/user_display.py` — `resolve_users(ids)` (батч, один запит; `system`/`guest`
  → `pgettext("user", …)` «Система»/«Гість»; невідомий id показується як є), `user_names`,
  `user_name`, `name_user_columns`/`user_columns` (експорт). Endpoint
  `grunt.auth.user_api.users_display_api(ids)` (будь-хто з входом, ≤500 id, і неактивні).
- На резолвер переведено: стрічка активності (`attach_user_names`, WS-трансляція), реакції,
  таймлайн (`history.py`), бандл сайдбару (`people`), `resolve_reference_titles` для `User`
  (друк, «Пов'язані», віджети — читає як system, бо рядок User кожен бачить лише свій).
- Друк: стандартний шаблон — `users[doc.owner]`; у контексті кожного шаблону `users` (id → ПІБ
  для owner/modified_by/Link→User).
- Експорт (`_export_via_registry`, `export_csv`): колонки owner/modified_by/Link→User — ПІБ (Q4).
- Дашборди: групування chart/donut за Link-полем або owner/modified_by — назва запису (ПІБ), не id.
- Права: `User` — `select` для ролі «All» (як `list_colleagues_api`), `search_fields: ["email"]` —
  пікер людини шукає за ПІБ або email.
- Фронтенд: `src/core/users.ts` — реактивний кеш, батч за тік (`userName/userAvatar/userInitials`,
  `ensureUsers`, `resolveUserNames`, `primeUsers` з бандла сайдбару та списку колег).
  Підключено: сайдбар (`personName` → довідник), канбан (`owner__label/__image`), Link→User у
  формі, групи у списку й звіті (`__label`), CSV звіту (ПІБ), фолбеки `user_name` у
  таймлайні/стрічці, фільтр списку — «Created by»/«Last updated by» як Link→User (вибір людини),
  заголовок чипа фільтра за User через довідник.
- Тести: `tests/test_user_display.py`, `frontend/src/core/__tests__/users.spec.ts`.
- Свідомо не чіпали: `@email` у тексті коментаря (людина ввела адресу — читабельно);
  `RowCondition` owner/modified_by лишились Data (порівняння з `user` працює з id).

### Етап 4. Перемикач (ламає сумісність) — `!`
- `User.autoname` → id (формат — §4 Q1).
- Alembic-міграція: кожному користувачу — id; переписати **всі** колонки з реєстру у
  всіх таблицях (ядро + встановлені застосунки) в одній транзакції; системні
  `system@…`/`guest@…` → `system`/`guest`; літерали в скриптах/фільтрах — за звітом
  етапу 0 (переписати або попередити).
- Інвалідувати сесії й кеші (JWT зі старим `sub` → повторний вхід).
- Порядок: міграція ядра знає лише метадані; поля застосунків беруться з реєстру на сайті.
- Тести на sqlite і postgres; прогін на копії бази проду.

### Етап 4 — зроблено (02.12)
- `grunt/auth/user_id_migration.py` — `migrate_user_ids(conn, dry_run, orphans)`: один прохід
  на sync-з'єднанні в транзакції викликача (Alembic `0031_stable_user_ids`, CLI
  `grunt users migrate-ids [--dry-run] [--orphans archive|keep]`).
- Карта «старе → id» будується з таблиці `User`: користувач з `@` у `name` → новий hash
  (email лишається); плюс `email → name` кожного користувача; плюс `LEGACY_NAMES`
  (`system@grunt.local`/`Administrator`/`Crystal Finance sync` → `system`, `guest@…` → `guest`).
  Тому **ідемпотентно**: другий прогін нічого не знаходить, а прогін після етапу 6 (застосунок
  зробив Data-поле з адресою Link→User) доперепише лишки.
- Реєстр місць — з визначень у БД, **злитих з JSON ядра** (Alembic іде до sync DocType, а
  етап 1 змінив поля в JSON), звірених з реальними колонками: owner/modified_by, Link→User,
  MultiLink (`link_name` і `parent_name` для User), дочірні рядки User (`parent_name`),
  посилання на документ User — DynamicLink і пари `DOC_REF_FIELDS` (DocLink, DocVersion,
  Comment…; храповик `unregistered_doc_refs`), JSON-значення на будь-якій глибині й ключі
  (`_seen`, фільтри, знімки; рядки про сам документ User не чіпаються — там адреси).
- Код (Code-поля, `*condition*`/`*formula*`/`*script*`/`*query*`) — лише звіт «змініть руками».
- Після перейменування: усі `UserSession` закриваються (повторний вхід), записи пошуку User
  видаляються й позначаються застарілими (переіндексація на кроці 3 того ж `grunt migrate`).
  `grunt migrate` після будь-якого Alembic-оновлення скидає Redis-кеші сайту
  (`grunt.cache.site.drop_site_caches`); пам'ять процесів — перезапуск.
- Перевірка після: `report.leftovers` — значення в колонках користувача, що не є id.
- Тести: `tests/test_migration_user_ids.py` (sqlite і postgres), храповик у `test_user_refs.py`,
  `drop_site_caches` у `test_multi_worker.py`.
- **Прогін на копії dev2 (02.12):** 7 користувачів → hash, 8 архівних, 889 997 значень
  (owner/modified_by/Link 884 824, DocLink/DocVersion/… 4 824, JSON 338, UserRole 11),
  1 сесія; лишків 0; ~3 с (SQLite). Повторно — 0.
- Не зроблено: прогін на копії **проду** (доступу немає — власник, `--dry-run` перед оновленням).

### Етап 5. Зміна email з підтвердженням
- Користувач (або адмін) вводить нову адресу → лист з посиланням на нову → після
  підтвердження змінюється лише `User.email`. Повідомлення на стару адресу.
- Унікальність email без урахування регістру.

### Етап 5 — зроблено (02.12)
- `grunt/auth/email_change.py`: `request_email_change` → `User.pending_email` + SHA-256 токена
  (`email_change_token`, `email_change_expires_at`, 24 год), лист **на нову адресу** з
  `{origin}/confirm-email?token=…`; новий запит замінює попередній, `cancel_email_change`;
  `confirm_email_change` — без входу (посилання можуть відкрити на іншому пристрої), перевіряє
  строк і що адресу тим часом ніхто не зайняв, пише через `documents.save_doc` (версія, кеш).
- `on_user_update` (doc_event `User.after_update` у `core_hooks`, бо контролер не може
  імпортувати модуль листів — цикл імпортів): будь-яка зміна email (посилання або адмін у формі)
  → лист **на стару адресу**, скидаються `reset_token`, незавершений запит і `EmailLoginToken`
  старої адреси.
- API (`user_api`): `request_email_change_api(new_email, user_id?, current_password?)` — своя
  адреса лише з поточним паролем (якщо він є: вкрадена сесія не має переносити обліковий запис
  на іншу пошту), чужа — `grunt.manage_users`; `cancel_email_change_api`,
  `confirm_email_change_api`; `whoami.pending_email` (лише поки посилання чинне).
- Унікальність без регістру: `normalize_email` (trim + lower) у `grunt/auth/addresses.py`;
  `User.validate` нормалізує й перевіряє `email_taken` (CONFLICT); `get_user_by_email` і
  `users_for_addresses` шукають нормалізовано. Міграція `0032_user_email_case` переводить наявні
  адреси в нижній регістр; дві адреси, що різняться лише регістром, лишає й пише в лог.
- Сам користувач email у формі не змінює (як і раніше — `_GUARDED_USER_FIELDS`), поле для нього
  read-only; адміністратор може виправити у формі напряму (старій адресі все одно лист).
- Фронтенд: дії «Змінити email» / «Скасувати зміну email» у `User.js`, сторінка
  `/confirm-email` (`ConfirmEmail.vue`, публічна), `authApi.confirmEmailChange`.
- Побічний ефект: access-токен несе `sub` = email → після зміни старі токени недійсні,
  браузер бере новий через refresh-сесію.
- Тести: `tests/test_email_change.py` (потік, пароль, права, регістр, гонка, скасування,
  строк, форма, міграція), `test_user.py`.

### Етап 6. Застосунки
mlt_portal, letter, hrm, idoc, inventory, crystal_finance, cms, translate, esign,
opendata, hromada_it (lagoo — як завжди, згодом): `manager.email == user` → `manager == user`,
`user_email()` → за класифікацією етапу 2, фікстури з email, `required_grunt`.
Випуск застосунків — після випуску ядра з етапом 4.

### Етап 6 — хід (02.12, четверта сесія)
- **Порядок випуску.** Ядро на develop уже без `grunt.local.user_email` і `system@grunt.local`,
  а застосунки мають `required_grunt >= 0.26`: випуск v0.28.0 до їхніх PR ламає
  кожен застосунок, що ще кличе `user_email`. Тому: спершу PR застосунків (щонайменше тих, що
  на проді: mlt_portal + cms), потім випуск ядра v0.28.0, потім злиття й випуск застосунків з
  `required_grunt >= 0.28`.
- **Як тестувати застосунок проти ядра з develop**, не чіпаючи dev2 (dev2 крутиться з
  `my-site/apps/grunt`, там develop ще до #394 і без міграцій 0031/0032):
  `PYTHONPATH=/home/grunt/worktrees/grunt-user-refs ../grunt/.venv/bin/python -m pytest tests`;
  pyright — конфіг зі `extraPaths` на worktree (той самий шлях — першим).
- **mlt_portal#21** (гілка `feat/user-ids`, у репо немає develop — PR у master; злити після v0.28.0):
  `api.edit_url` → `user_id()`; `archive/owners.py`, `archive/dump.py` — `SYSTEM_USER_ID`,
  автори за `User.name`, пошук за нинішньою адресою (`normalize_email`; колишню адресу, що була
  `name`, обліковий запис більше не пам'ятає); тести — id, відмінні від адрес (`u-admin` /
  `u-admin@mlt.test`), нові тести на `files-owners` і `dump-meta`; `required_grunt >= 0.28`.
  114 тестів, pyright 0, ruff чисто. `manager.email == user` у порталі немає.
- **cms#4** (`feat/user-ids` → master; злити після v0.28.0 разом з mlt_portal#21): `edit_url` →
  `user_id()`; `WebFormService.submit(user_id=…)` (було `user_email=`) — власник id, підтвердження
  на адресу через `address_of`; тести — `GUEST_USER_ID`, id ≠ адреса, новий тест на адресу
  підтвердження; `required_grunt >= 0.28`. 42 тести (mlt_portal з цією гілкою — 114), pyright 0.
- **Решта застосунків (02.12)** — PR у master кожного, злити після v0.28.0, `required_grunt >= 0.28`;
  ✱ — справжні баги на новому ядрі (тести на них додано):
  esign#4 (✱ `signed_by`/`uploaded_by` писали email), letter#7 (✱ «Мій підрозділ» шукав
  `Employee.user_id == email`), hromada_it#2 (`imported_by`, користувач фонової дії),
  official_documents#2 (✱ імпорт порівнював `uploaded_by` з email — усі файли «не знайдено»),
  crystal_finance#5 (✱ сповіщення синхронізації на email), hrm#7 (`PayrollKind` — `SYSTEM_USER_ID`
  замість неіснуючого «Administrator»; давній тест зі статусом «Проект»), opendata — **лише
  локальний коміт `e7bca96`: у репо немає remote** (✱ відповідальний за адресою через
  `user_for_address`; давнє падіння XLSX→CSV — `attached_to_id` запису, якого ще немає).
  idoc, inventory, scan — без змін (тести зелені); translate, ua_tools — тестів немає;
  lagoo — згодом. Злито 02.12 (див. «Завершення»).
- **Ядро, дрібниці — гілка `refactor/user-id-naming` (02.12):** докстрінги, що казали «email»
  про id (permissions/*, `metadata/permission.py` `match`, `data_import`, `storage/signing`,
  `publish`, `local`, `versioning`, `_seen`), `email` → `run_as` в `automation/runner.py` /
  `trial.py`, параметри `user_email` → `user` (у `tasks/doc_method.py` — `user_id`);
  `BulkDeleteTask` приймав і `user`, і `user_email` з тим самим id — лишився `user`.
  Попутно дві помилки, що ховались за id ≡ email у тестах: дайджест сповіщень шукав
  `NotificationLog.user` за адресою (листи не йшли нікому), `ApiKey.validate` питав ролі за
  адресою (ключ з ролями не створювався). Тести тепер з id ≠ email.

### Завершення (02.12)
- **Випуск:** v0.28.0 (Grunt#399, 02.12) — після злиття PR застосунків, що на проді.
  mlt_portal v0.7.0 — PR mlt_portal#22 (`chore(release)`), тег ставиться при злитті; решта
  застосунків тегів не має — ставляться з master.
- **dev2:** ядро develop (v0.28.0), застосунки на master; бекап `20261202-125740`;
  `grunt migrate` (0031/0032) пройшов по всіх сайтах, у тому числі lagoo; повторний
  `grunt users migrate-ids --dry-run` — 0 змін.
- **Поза задачею, лишається:**
  - прод — оновлює власник: `grunt db backup`, `grunt users migrate-ids --dry-run`, потім
    `grunt migrate`; після — повторний вхід усіх користувачів (сесії закриваються);
  - opendata — коміт `e7bca96` лише локально (у репо немає remote);
  - lagoo — окремого PR не було: дані мігровано, викликів `user_email`/`system@grunt.local` у
    коді немає; тести проти v0.28.0 — згодом;
  - idoc, inventory, scan, translate, ua_tools — змін не потребували.
- **Урок:** id ≡ email у тестах ховав баги (дайджест, ролі ApiKey, `Employee.user_id`,
  `uploaded_by`). Тести, що створюють користувачів, мають давати id, відмінний від адреси.

### Як подано на рев'ю (02.12)
CodeRabbit рев'юїть не більше 100 файлів у PR, а вся задача ядра — ~230 файлів. Тому стек
із трьох PR (одна задача — один «головний» PR у develop):
1. `feat/user-refs` → `develop` — ядро ідентичності (auth, api, db/міграції, document,
   metadata, cli, cache, i18n, шаблони листів, план) з тестами — 91 файл;
2. `feat/user-refs-2` → `feat/user-refs` — решта бекенду з тестами — 97 файлів;
3. `feat/user-refs-3` → `feat/user-refs-2` — фронтенд — 42 файли.
Зливати знизу: 3 → 2, 2 → 1, потім 1 → develop. Зелений лише весь стек. Для 2 і 3 (база не
develop) рев'ю CodeRabbit запускається коментарем `@coderabbitai review`.

---

## 3. Ризики
- Пропущена колонка → «осиротілі» email після міграції. Захист: реєстр + звіт етапу 0 +
  перевірка після міграції (жодного значення поза множиною id).
- Зовнішні системи, що знають користувача за email (агенти, API-клієнти, айДок): API
  приймає email там, де людина його вводить (`grunt.context(user="a@b")`), але зберігає id.
- Прод оновлює власник; міграція має бути ідемпотентною й мати dry-run.

---

## 4. Питання до власника
- **Q1. Формат id.** (а) випадковий `hash` (10 hex, як `autoname: hash`) — без
  персональних даних у посиланнях і журналах, допомагає #347 (анонімізація);
  (б) читабельний (`ivanenko-o`) — видно в БД, але знову «змінюється з прізвищем».
  Рекомендую (а).
- **Q2. Службові користувачі:** `system` / `guest` як name. Рекомендую так.
- **Q3. `grunt.context(user=…)`, `run_as_user`, API:** приймати і id, і email (пошук за
  email), зберігати id. Рекомендую так.
- **Q4. Експорт/звіти:** у колонці користувача — ПІБ (а id — окремо за бажанням).
  Рекомендую ПІБ.
- **Q6. «Сироти»** (значення без користувача) при міграції. **Рішення власника (02.12): (а)** —
  на кожну адресу без користувача заводиться **неактивний** користувач (`is_active=0`,
  `full_name` = адреса, новий hash); не-адреси (напр. «Some Name») лишаються й показуються у
  звіті. Людина з такою адресою при реєстрації впреться в «email зайнятий» — адмін активує
  архівного (історія приєднається). `--orphans keep` — лишити рядок-адресу як є.
- **Q7. Міграція наявних користувачів** — **рішення власника 02.12: (а)**, новий id усім (рекомендація (б) відхилена). (знахідка 01.12: `autoname: hash` поважає явний
  `name`). (а) як у плані — кожному новий hash і переписати всі колонки реєстру (~1 млн
  рядків на dev2); (б) наявні користувачі **зберігають** свій `name` (колишній email) як
  незмінний id, hash — лише новим; зміна email (етап 5) міняє тільки поле `email`. (б) прибирає
  найризиковішу частину етапу 4 (масовий перезапис), ціна — у старих посиланнях лишається
  рядок, схожий на (можливо вже не чинний) email. Рекомендую (б), а перезапис на hash
  зробити окремою командою пізніше, якщо знадобиться (напр. для #347).
- **Q5. Порядок:** етапи 0–3 випускати поступово (нічого не ламають), 4–6 — одним
  мінорним випуском ядра + застосунків. Рекомендую так.
