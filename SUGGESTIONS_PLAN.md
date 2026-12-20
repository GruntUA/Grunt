# Пропозиції змін від інтеграцій — дизайн і план

Живий план. Оновлюється після кожного кроку: що зроблено, що далі, які рішення прийняті.
Новий чат з Claude починає звідси.

Оновлено: 2026-12-06 (реалізовано, чекає рев'ю й комітів)

---

## Навіщо

Інтеграції (айДок, Crystal Finance, далі інші) отримують дані ззовні й мають їх у документах
Ґрунту. Зараз кожен застосунок робить це по-своєму:

- **айДок** ([idoc/hr.py](../idoc/idoc/hr.py)) мовчки заповнює порожні поля Employee через
  `grunt.db.bulk_update` — без версії, без сліду в історії. Розбіжності (статус, відділ, посада,
  дата народження) пише текстом в окремий DocType `IdocStaffCheck`.
- **Crystal Finance** тримає копію картки ОЗ у `CrystalFinanceCard` і пише статус звірки текстом
  (`⚠ Розбіжність`, `cf_card_status` на Asset).

**Біль:** розбіжності живуть в окремих DocType, тому дані важко звести до одного джерела правди.
Людина читає текст «у Ґрунті X, в айДок Y» і переносить руками.

**Мета:** у кожного поля одне джерело правди. Інтеграція або пише поле (якщо воно її),
або пропонує зміну, яку людина приймає однією кнопкою в самому документі. Окремі DocType
розбіжностей у застосунках зникають.

## Цілі

- Загальний механізм ядра «пропозиція змін» для будь-якого DocType і будь-якої інтеграції.
- **Власник поля**: інтеграція оголошує для поля режим — `own` (пише напряму),
  `fill` (заповнює порожнє), `suggest` (пропонує).
- Один виклик інтеграції замість власної логіки «заповнити / порівняти / записати звірку».
- Пропозиції видно у формі документа: прийняти / відхилити по одній або всі.
- Загальний список відкритих пропозицій із фільтром за джерелом і масовими діями.
- Будь-яка зміна, внесена інтеграцією чи прийнята з пропозиції, видна в історії версій
  з джерелом («айДок»).
- Пілот: айДок повністю переходить на механізм, `IdocStaffCheck` видаляється.

## Не цілі (цей проєкт)

- Перенесення Crystal Finance (дані картки ОЗ у поля-розширення Asset, видалення DocType
  Crystal) — окремий наступний проєкт на цьому механізмі.
- Пропозиції від користувачів (режим «пропонування» як у редакторах тексту).
- Редагування пропонованого значення перед прийняттям (людина може прийняти, а потім виправити).
- Поля дочірніх таблиць — лише поля самого документа.
- Сповіщення про нові пропозиції (можна додати правилом Notification пізніше).

## Анти-цілі (провал, навіть якщо технічно працює)

- Інтеграція мовчки перезаписує поле, яким володіє Ґрунт.
- Кожна синхронізація плодить нові записи пропозицій чи версії документа, коли нічого не змінилось.
- Відхилена пропозиція з тим самим значенням повертається після кожної синхронізації.
- Розбіжності знову опиняються в окремій таблиці застосунку, а не біля документа.
- Прийняття обходить валідацію, дозволи чи workflow документа.

## Обмеження

- Запис документа — лише через звичайний конвеєр збереження (валідація, контролери, версії,
  події, автоматизації), не `bulk_update`.
- Без згадок інших фреймворків і Claude в коді/issues (правило репо).
- Застосунок, що використовує механізм, піднімає `required_grunt` у тому ж PR.
- Дві інтеграції не можуть володіти (`own`) одним полем — відмова на install/migrate,
  як у `conflicts.py`.

## Підходи

Розглянуто три (вибір — у розмові 2026-12-06):

- **А. Загальний DocType пропозицій у ядрі + власник поля** — **обрано.** Одне місце для всіх
  інтеграцій, застосунки нічого свого не тримають. Ціна — нова сутність ядра й міграція
  `IdocStaffCheck`.
- Б. Пропозиції всередині документа (приховане JSON-поле / дочірня таблиця в кожному DocType) —
  відкинуто: кожна синхронізація = версія документа, немає загального списку, правка схеми
  кожного DocType.
- В. DocType застосунків лишаються, ядро дає лише протокол «застосувати» — відкинуто: розбіжності
  так і лишаються окремо, біль не знімається.

## Дизайн

### Модель: `ChangeSuggestion` (core, модуль `integrations`)

| Поле | Тип | Призначення |
|------|-----|-------------|
| `ref_doctype` | Link DocType | цільовий DocType |
| `ref_name` | Dynamic Link | цільовий документ; порожньо для `kind=Create` |
| `kind` | Select: Update / Create / Note | зміна поля / створити документ / пояснення без поля |
| `fields` | Data | ключ групи: відсортовані fieldname через кому (лише для Update) |
| `current_value` | JSON | `{field: значення}` у документі на момент пропозиції (для показу) |
| `proposed_value` | JSON | `{field: значення}`; для Create — поля нового документа |
| `source` | Data | назва застосунку-джерела (`idoc`) |
| `source_key` | Data | стабільний ключ сутності в джерелі (логін, інв. номер) |
| `note` | Small Text | пояснення для людини |
| `status` | Select: Open / Accepted / Rejected / Outdated | |
| `resolved_by`, `resolved_at` | Link User, Datetime | хто й коли закрив |

- **Update може змінювати групу полів** (рішення 2026-12-06): напр. `status` + `dismissal_date`.
  Група приймається або відхиляється лише цілком — щоб не лишити «статус змінено, дата порожня».
  Звичайна пропозиція — група з одного поля.
- Унікальність відкритої пропозиції: (`source`, `ref_doctype`, `ref_name` або `source_key`, `fields`).
  Повторна пропозиція з тим самим значенням оновлює існуючий запис лише якщо щось змінилось.
- `track_changes` вимкнено — сама пропозиція версій не потребує.
- Дозволи: читати пропозицію може той, хто читає `ref` документ; приймати/відхиляти — той,
  хто може писати це поле документа (для Create — створювати документ цього DocType).

### Власник поля

Застосунок оголошує в `hooks.py`:

```python
field_sources = {
    "Employee": {
        "idoc_login": "fill",  # людина може вписати логін вручну (неоднозначні ПІБ)
        "birth_date": "fill",
        "department": "suggest",
        "position": "suggest",
        "status": "suggest",
    },
}
```

Поле без оголошення для цього джерела — інтеграція його не змінює (помилка в dev, ігнор у проді —
на розсуд виконавця). Поле з `own` у формі лише для читання з позначкою «з <джерела>».
Конфлікт `own` між застосунками — відмова на install/migrate.

### API для інтеграцій

```python
await grunt.sync_values(
    "Employee",
    name,
    {"birth_date": d, "position": "…"},
    source="idoc",
    source_key=login,
    notes={"position": "…"},
)
```

Для кожного поля за режимом:

- `own` — записати, якщо відрізняється.
- `fill` — записати, якщо в документі порожньо; якщо людина вже заповнила інше — Update-пропозиція
  (рішення виконавця 06.12).
- `None` у пропонованому — значення, якого джерело не знає: різниці не створює, при прийнятті
  поле лишається як є.
- `suggest` — відрізняється → відкрити/оновити Update-пропозицію; збігається → відкриту
  пропозицію закрити як Outdated.
- Групу полів інтеграція передає явно: `groups=[("status", "dismissal_date")]` — поля групи
  мають бути `suggest`; пропозиція відкривається, якщо відрізняється хоч одне поле групи.

Усі записи одного виклику — одне збереження документа через звичайний конвеєр, від імені
системи з `source`. Нічого не змінилось → жодного запису й версії.

*Рішення виконавця дизайну (2026-12-06):* якщо збереження не пройшло валідацію з причин, не
пов'язаних із синхронізованими полями (старі картки з порожніми обов'язковими полями,
правила #321, блокування workflow #361), документ пропускається, синхронізація йде далі, а на
документі з'являється Note з текстом помилки. Валідацію для системних записів не обходимо.

Додатково:

- `grunt.suggest_create(doctype, values, source=, source_key=, note=)` — Create-пропозиція.
- `grunt.suggest_note(doctype, name | None, source=, source_key=, note=)` — Note-пропозиція.
- `grunt.sweep_suggestions(source, seen_keys)` — для повних синхронізацій: відкриті пропозиції
  джерела, ключів яких цього разу не було, закрити як Outdated.

### Відхилення й застарівання

- **Відхилення діє, поки не зміниться ні значення в документі, ні в джерелі** (рішення 2026-12-06).
  Rejected пам'ятає `current_value` і `proposed_value`: змінилось будь-яке — це нова відкрита
  пропозиція; обидва ті самі — мовчить. «Назавжди» не відхиляємо: справжня розбіжність
  не повинна губитися.
- **«Зрозуміло» на Note** мовчить, поки не зміниться текст пояснення або поки проблема не зникне
  (sweep закриває Note) і не з'явиться знову.
- Людина вручну змінила поле так, що воно збігається з пропонованим → пропозиція Outdated
  (перевірка після збереження документа).
- Документ видалено → його пропозиції видаляються.

### Прийняття

- Update: зберегти документ від імені користувача (валідація, дозволи, workflow), у версії —
  `user` = користувач, `source` = джерело. Якщо значення в документі змінилось після
  `current_value` — показати попередження, але дозволити.
- Create: відкрити форму нового документа з `proposed_value` як пресетом; після збереження
  пропозиція Accepted і (за наявності) ref на створений документ.
- Note: лише «Зрозуміло» (= Rejected) і посилання «Відкрити».
- «Прийняти всі» у формі — одне збереження документа з усіма Update.

### Історія

`DocVersion` отримує поле `source` (порожнє = звичайна правка). В історії форми: «айДок» замість
користувача для `own`/`fill`; «Іван Петренко, з айДок» для прийнятих пропозицій. Відповідно
в ActivityLog.

### UI

- **Форма документа:** панель над полями (поруч із `FormDashboard`), якщо є відкриті пропозиції:

  ```
  ┌ Пропозиції від айДок (2) ──────────────────────── [Прийняти всі] ┐
  │ Посада      Спеціаліст → Головний спеціаліст   [Прийняти] [✕]   │
  │ Відділ      Відділ кадрів → Сектор персоналу   [Прийняти] [✕]   │
  │ ⓘ Логіна з картки немає серед працівників айДок   [Зрозуміло]    │
  └──────────────────────────────────────────────────────────────────┘
  ```
  Поле з відкритою пропозицією — маленька позначка біля підпису.
- **Список `ChangeSuggestion`:** фільтри за джерелом, DocType, статусом; масові «Прийняти» /
  «Відхилити»; Create-пропозиції — кнопка «Створити».
- Пункт меню — на розсуд виконавця (ймовірно, в розділі адміністрування / в меню застосунку
  джерела через внесок у меню).

### Пілот: айДок

| Зараз | Стає |
|-------|------|
| `_fills` (idoc_login, birth_date, department, контакти) | `sync_values` з `own`/`fill` |
| `_issues` K_DIFF (відділ, посада, дата народження) | `suggest`; посада — Link на `Position`: немає запису з такою назвою → Note замість Update |
| статус «працює/звільнений» | група `status` + `dismissal_date` (якщо поле є): в айДок не працює → «Звільнений» + дата, якщо айДок її дає, інакше «Прийняти» підставляє значення у форму без збереження й людина дописує дату (виняток із не-цілі «редагування перед прийняттям»: лише незаповнені поля групи); працює, а картка «Звільнений» — Note (на яке значення повертати, айДок не знає) |
| K_NO_CARD | Create-пропозиція з ПІБ, логіном, відділом, посадою; у тексті — «або впишіть логін у наявну картку» |
| K_AMBIGUOUS (кілька карток з ПІБ) | Note без `ref_name`, у тексті — посилання на картки |
| K_GONE (логін зник) | Note на картці |
| K_DEPT (відділ без відповідника) | Note на DocType Department без `ref_name` |
| `write_checks` + видалення зниклих | `sweep_suggestions("idoc", seen)` |

Після переходу: міграція застосунку видаляє `IdocStaffCheck` (таблиця, пункт меню
у `00_menu.json`), тести `test_sync.py` переписуються на пропозиції. `required_grunt` — dev-версія
develop.

## Що лишається виконавцю

- Точні назви API (`sync_values` / `suggest_*`) і де вони живуть у пакеті ядра.
- Поведінка `fill`, коли поле вже заповнене іншим значенням.
- Пункт меню списку пропозицій.
- Вигляд панелі у формі в межах shadcn як є (без перестилізації).
- Порядок PR: ядро (модель, API, історія, UI) → айДок. Одна задача = один PR на репо.

## Журнал

- 2026-12-06 — дизайн написано, обрано підхід А. Після рецензії: idoc_login → fill; збій
  валідації → Note; посада без запису Position → Note; групи полів; відхилення до зміни значень.
- 2026-12-06 — реалізовано Task 1–9 і фікси фінального рев'ю (прийняття групи, закриття `:error`,
  регістр логіна айДок, приховані поля в `list_for`).
- 2026-12-06 — закрито відкладене: `own` з `None` пропускається; `_same` зводить число/рядок
  і дати; зміна `groups` робить стару групу застарілою; `mark_created` вимагає `create`;
  `drop_on_delete` лише для DocType з джерелами й ставить «Застаріла» замість видалення;
  прапорець `has_field_sources` у meta (панель не ходить за пропозиціями без нього); панель
  показує живе поточне значення; позначка «Пропонує {source}: …» в описі поля; розділ
  `references/integrations.md` у grunt-agent-skills (гілка docs/change-suggestions).
- 2026-12-06 — рев'ю CodeRabbit на #432: нова пропонована величина — нова пропозиція (стару
  outdated); відхилення мовчить лише до зміни пропозиції; «0012» ≠ «12» для текстів; стара група
  закривається й коли значення збіглися; outdated зберігає, хто відхилив; запис `sync_values`
  спирається на прочитану копію; прийняття пропозиції створення спершу забирає її (без дубля);
  видалений під час прийняття документ не зупиняє решту; `mark_created` — лише документ,
  створений цим користувачем після пропозиції; пояснення на документі — лише для оголошеного
  DocType; `field_sources` у межах сайту, з кількох модулів hooks, до `after_install`; панель не
  приймає при незбережених змінах і повідомляє про невдале відхилення; список попереджає про
  застарілі; джерело лишається на згорнутому кроці workflow; статус «Відкрита».
  Не змінювали: застарілу пропозицію застосовуємо з попередженням (форма показує живе значення);
  одночасні синхронізації одного ключа не серіалізуємо (рідко, дубль людина відхиляє).

---

# План реалізації

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** пропозиції змін від інтеграцій у ядрі й перехід айДок на них з видаленням `IdocStaffCheck`.

**Architecture:** власник поля — hook `field_sources` у реєстрі ядра; `grunt.sync_values` пише
`own`/`fill` одним `save_doc` під контекстом джерела (ContextVar → `DocVersion.source`), а
`suggest` — записи `ChangeSuggestion`. Користувач бачить і приймає їх через whitelisted API
з перевіркою дозволів на цільовий документ; панель у формі над `FormDashboard`.

**Tech Stack:** Python 3.15 async, SQLAlchemy, pytest (`ctx` фікстура), Vue 3 + shadcn-vue, vitest.

**Spec:** верхня частина цього файла (розділи «Навіщо»…«Пілот: айДок»).
- 2026-12-07 — рев'ю CodeRabbit на #434: `access_from_roles` (DocType) — System Manager бачить усі
  пропозиції, зокрема на DocType без його читання й осиротілі; `All` — лише через документ/DocType;
  `after_read` `hide_target_fields` прибирає значення прихованих полів цілі; пояснення без документа
  на DocType у циклі — на рівні DocType; інспектор показує `own_rule_roles`.
- 2026-12-07 — друге рев'ю #434: `grunt.get_value` віддає хукам `after_read` рядок і повертає те, що
  вони лишили (маскування секретів і значень пропозицій працює й тут); `masked_fields` (DocType) —
  поля, які маскує хук: ніхто, крім `access_from_roles`, не фільтрує/сортує/групує/агрегує/шукає за
  ними (403); `hide_target_fields` fails closed. Хуки ядра best-effort — Grunt#437.
- 2026-12-07 — четверте рев'ю #434: доступ «DocType без документа» — лише з `access_from_doctype`
  (DocType; у `ChangeSuggestion` увімкнено), інакше файл, завантажений із нової форми, ставав
  видимим читачам DocType; пояснення пропозиції створення чиститься, коли ключі `proposed_value`
  приховані; `Cls.get_list(fields=["*"])` знову повертає весь рядок.
- 2026-12-15 — Grunt#435: `access_from_fields` (DocType; у `ChangeSuggestion` — `"fields"`):
  пропозиція, що називає поле, приховане від читача на цільовому DocType, не читається взагалі —
  ні в списку, ні в лічильниках, ні у формі (умова в тому ж предикаті `_followed`); System Manager
  (`access_from_roles`) бачить їх, значення далі маскує `hide_target_fields`; інспектор показує
  приховані поля в `followed`.
- 2026-12-07 — джерело показується назвою застосунку (`[tool.grunt] title`, «айДок», «Crystal
  Finance»): `source_titles`, `source_title` у `list_for` і хронології, підказка own-поля
  (гілка `fix/source-app-title`). Crystal Finance на пропозиціях — `CARDS_PLAN.md` у crystal_finance.

## Global Constraints

- Запис документа — лише `grunt.save_doc` / `grunt.new_doc`, не `bulk_update`.
- Валідацію для системних записів не обходимо (`ignore_required` не ставити).
- Без згадок інших фреймворків і Claude в коді, docstring-ах, issues, PR; без Co-Authored-By.
- `components/ui/` не правити, shadcn як є.
- ruff запускати окремо в каталозі кожного застосунку; I001/format приймати як є.
- vitest: перевіряти код виходу, не лише «N passed».
- Ядро: гілка `feat/change-suggestions` → PR у `develop`, один PR. айДок: така сама гілка → PR,
  `required_grunt` на dev-версію develop. Не комітити без рев'ю власника.
- Нове поле core DocType → `grunt migrate --site dev2.itmlt.win` після злиття.

## Review Focus

- Синхронізація без змін двічі поспіль → 0 нових версій, 0 нових/оновлених пропозицій (тест у Task 4).
- Відхилено, потім джерело пропонує те саме → тиша; документ змінили вручну на третє значення →
  нова відкрита пропозиція (тест у Task 4).
- Користувач без права запису на документ викликає `accept` → відмова, пропозиція Open (тест у Task 5).
- Документ став невалідним з інших причин → синхронізація інших документів не падає, на ньому Note
  (тест у Task 4).
- Прийняття, коли значення в документі вже змінилось після пропозиції → збереження відбувається,
  відповідь містить `stale: true` (тест у Task 5).

---

### Task 1: джерело зміни в історії версій

**Files:**
- Modify: `grunt/local.py` — ContextVar `_change_source_ctx: ContextVar[str | None]`
- Modify: `grunt/document/versioning.py` (`create_version(..., source: str | None = None)`)
- Modify: `grunt/document/update_side_effects.py` — передати `change_source()` у `create_version`
- Modify: `grunt/document/doctypes/DocVersion/DocVersion.json` — поле `source` (Data, read_only)
- Test: `tests/test_change_source.py`

**Interfaces:**
- Produces: `grunt.local.change_source() -> str | None`; контекст-менеджер
  `grunt.local.with_change_source(source: str | None) -> Iterator[None]`.

- [ ] **Step 1: тести** — `test_version_records_source`: документ із `track_changes`, `save_doc` під
  `with_change_source("idoc")` → останній `DocVersion.source == "idoc"`;
  `test_version_without_source`: звичайний `save_doc` → `source is None`;
  `test_source_resets_after_block`: після виходу з блоку `change_source() is None`.
- [ ] **Step 2:** `uv run pytest tests/test_change_source.py -q` → FAIL.
- [ ] **Step 3:** реалізувати; ActivityLog — передати `source` у `pipeline.changes_recorded`, якщо він
  має місце для метаданих, інакше лише DocVersion.
- [ ] **Step 4:** тести → PASS; `uv run pytest tests/test_versioning*.py -q` → PASS.
- [ ] **Step 5:** коміт `feat(versions): record change source`.

### Task 2: власник поля — hook `field_sources`

**Files:**
- Create: `grunt/integrations/field_sources.py`
- Modify: `grunt/apps/consumers.py` — `@consumer("field_sources")`
- Modify: `grunt/startup/app_install.py` (`_check_conflicts`) — відмова при двох `own`
- Test: `tests/test_field_sources.py`

**Interfaces:**
- Produces:
  - `Mode = Literal["own", "fill", "suggest"]`
  - `register_field_sources(app: str, mapping: dict[str, dict[str, Mode]]) -> None`
  - `field_mode(doctype: str, field: str, source: str) -> Mode | None`
  - `field_owner(doctype: str) -> dict[str, str]` — `{fieldname: app}` для `own`
  - `own_conflicts() -> list[tuple[str, str, list[str]]]` — `(doctype, field, apps)`
  - `FieldOwnerConflictError(Exception)`

- [ ] **Step 1: тести** — реєстрація двох застосунків з різними полями → `field_mode` повертає кожному
  своє, чужому — `None`; два `own` на одне поле → `own_conflicts()` непорожній і `_check_conflicts`
  кидає `FieldOwnerConflictError`; `own` + `suggest` різних застосунків на одне поле — дозволено.
- [ ] **Step 2:** FAIL. **Step 3:** реалізувати (реєстр — модульний dict, перереєстрація застосунку
  при reload замінює його записи). **Step 4:** PASS. **Step 5:** коміт `feat(integrations): field_sources hook`.

### Task 3: DocType `ChangeSuggestion`

**Files:**
- Create: `grunt/integrations/doctypes/ChangeSuggestion/ChangeSuggestion.json`, `__init__.py`,
  `change_suggestion.py`
- Test: `tests/test_change_suggestion_doctype.py`

**Interfaces:**
- Produces: DocType з полями зі специфікації (`ref_doctype`, `ref_name`, `kind`, `fields`,
  `current_value`, `proposed_value`, `source`, `source_key`, `note`, `status`, `resolved_by`,
  `resolved_at`); `track_changes: false`; індекс на (`source`, `ref_doctype`, `ref_name`,
  `status`). Пряма роль у `permissions` — лише System Manager; звичайні користувачі працюють
  через API Task 5.

- [ ] **Step 1: тест** — після старту DocType є в реєстрі; `new_doc("ChangeSuggestion", …)` з
  `kind="Update"` без `fields` → помилка валідації (контролер `validate`: Update вимагає `fields`
  і `ref_name`; Create вимагає порожній `ref_name`).
- [ ] **Step 2–4:** FAIL → реалізувати → PASS. **Step 5:** коміт `feat(integrations): ChangeSuggestion doctype`.

### Task 4: `sync_values`, `suggest_create`, `suggest_note`, `sweep_suggestions`

**Files:**
- Create: `grunt/integrations/suggestions.py`
- Modify: `grunt/__init__.py` — експорт чотирьох функцій
- Test: `tests/test_sync_values.py`

**Interfaces:**
- Consumes: `field_mode`, `with_change_source`, DocType `ChangeSuggestion`.
- Produces:
  - `async sync_values(doctype: str, name: str, values: dict[str, Any], *, source: str,
    source_key: str | None = None, notes: dict[str, str] | None = None,
    groups: Sequence[Sequence[str]] = ()) -> SyncResult`
  - `SyncResult` (dataclass): `written: list[str]`, `suggested: list[str]`, `closed: int`,
    `error: str | None`
  - `async suggest_create(doctype: str, values: dict[str, Any], *, source: str, source_key: str,
    note: str | None = None) -> str`
  - `async suggest_note(doctype: str, name: str | None, *, source: str, source_key: str,
    note: str) -> str`
  - `async sweep_suggestions(source: str, seen_keys: Collection[str]) -> int` — ключ =
    `source_key` або `ref_name`.

Правила (копія специфікації, тести — по одному на рядок):
`own` пише, якщо відрізняється; `fill` — лише якщо порожньо; `suggest` — відрізняється → Open
(оновити наявну, якщо змінилось `current_value`/`proposed_value`), збігається → Open стає Outdated;
група — одна пропозиція з ключем `",".join(sorted(fields))`; Rejected з тими самими
`current_value` і `proposed_value` — нову не відкривати; поле без режиму для джерела —
`ValueError` під `settings.dev`, інакше пропуск з `log.warning`; збій валідації `save_doc` →
`error` у результаті + `suggest_note` з текстом помилки, без винятку назовні; Note з тим самим
текстом, відхилена («Зрозуміло»), не відкривається знову.

- [ ] **Step 1: тести** — по одному на кожне правило вище, плюс п'ять пунктів Review Focus, що
  стосуються цього модуля (двічі без змін → 0 версій і 0 записів `ChangeSuggestion` змінено;
  відхилення/повтор/третє значення; невалідний документ не зупиняє наступний виклик).
- [ ] **Step 2–4:** FAIL → реалізувати → PASS. **Step 5:** коміт `feat(integrations): sync_values and suggestions`.

### Task 5: прийняття, відхилення, застарівання

**Files:**
- Modify: `grunt/integrations/suggestions.py` — whitelisted методи
- Modify: `grunt/core_hooks.py` — `after_save` (Outdated при збігу) і `after_delete` (видалити
  пропозиції документа) для всіх DocType, у яких є відкриті пропозиції
- Test: `tests/test_suggestions_accept.py`

**Interfaces:**
- Produces (whitelist, `/api/v1/method/grunt.integrations.suggestions.*`):
  - `list_for(doctype: str, name: str) -> list[dict]` — Open пропозиції; потрібне право `read`
    на документ; кожен запис має `labels` полів і `source_label` (назва застосунку)
  - `accept(names: list[str]) -> dict` — `{"accepted": [...], "stale": [...], "errors": {name: msg}}`;
    Update по одному документу — один `save_doc` під `with_change_source(source)` від імені
    користувача; Create тут не приймається (`errors`)
  - `reject(names: list[str]) -> int`
  - `mark_created(name: str, doc_name: str) -> None` — Create → Accepted з `ref_name`

- [ ] **Step 1: тести** — accept Update → поле змінено, `DocVersion.user` = користувач,
  `source` = джерело, статус Accepted; користувач без `write` → `errors`, статус Open; значення
  змінилось після пропозиції → збережено, ім'я в `stale`; reject → Rejected; ручне збереження
  документа зі значенням = пропонованому → Outdated; видалення документа → пропозиції зникли;
  `list_for` без права `read` → 403.
- [ ] **Step 2–4:** FAIL → реалізувати → PASS. **Step 5:** коміт `feat(integrations): accept and reject suggestions`.

### Task 6: панель у формі й поля «з джерела»

**Files:**
- Create: `frontend/src/components/views/form/SuggestionsPanel.vue`
- Create: `frontend/src/core/api/suggestions.ts` — обгортки `list_for`/`accept`/`reject`/`mark_created`
- Modify: `frontend/src/pages/desk/DocTypeForm.vue` — панель перед `<FormDashboard>`; після
  accept — перезавантажити документ
- Modify: віддача метаданих DocType (де формується meta для форми) — `field_owner` з Task 2;
  поле з власником у формі `read_only` + підпис «з <застосунку>»
- Test: `frontend/src/components/views/form/__tests__/SuggestionsPanel.spec.ts`

- [ ] **Step 1: тести** — рендерить рядок «підпис: старе → нове» на кожне поле групи; «Прийняти»
  викликає `accept([name])` і емітить `applied`; «Прийняти всі» — один виклик з усіма Update;
  Note показує текст і «Зрозуміло» → `reject`; Create — кнопка «Створити» емітить
  `create-new` з `proposed_value` як пресетом (подія як у `FormDashboard`); порожній список —
  нічого не рендерить. Відкриття форми з пресету, якщо значення групи неповні, — та сама подія.
- [ ] **Step 2:** `npx vitest run src/components/views/form/__tests__/SuggestionsPanel.spec.ts; echo $?` → FAIL.
- [ ] **Step 3:** реалізувати на `Card`/`Button`/`Badge` shadcn як є; після збереження нового
  документа зі сторінки, відкритої з Create, викликати `mark_created`.
- [ ] **Step 4:** PASS, код виходу 0; `npx vue-tsc --noEmit` → 0 помилок.
- [ ] **Step 5:** коміт `feat(form): change suggestions panel`.

### Task 7: список пропозицій, джерело в хронології, документація

**Files:**
- Modify: `frontend/src/components/views/sidebar/TimelineChanges.vue` — «айДок» або
  «<користувач>, з айДок», коли версія має `source`
- Modify: `ChangeSuggestion.json` — list view: колонки документ/поля/джерело/статус, стандартні
  фільтри; масові дії «Прийняти»/«Відхилити» через list actions з викликом Task 5
- Modify: фікстура меню адміністрування ядра — пункт «Пропозиції змін»
- Modify: `CHANGELOG.md`; обидві копії skill grunt-dev — розділ «Пропозиції від інтеграцій»
  (`field_sources`, `sync_values`, приклад)
- Test: `frontend/src/components/views/sidebar/__tests__/TimelineChanges.spec.ts` (створити, якщо
  немає) — версія з `source` показує назву джерела.

- [ ] **Step 1–4:** тест → FAIL → реалізувати → PASS; повний прогін:
  `uv run pytest -q -x`, `npx vitest run; echo $?` (0), `uv run ruff check . && uv run pyright` (0).
- [ ] **Step 5:** коміт `feat(integrations): suggestions list, timeline source, docs`; пуш гілки,
  PR у `develop` (після рев'ю власника).

### Task 8: айДок на пропозиціях

**Files (репо `apps/idoc`):**
- Modify: `idoc/hooks.py` — `field_sources` для Employee: `idoc_login`, `birth_date`,
  `work_email`, `work_phone` — `fill`; `department`, `position`, `status`, `dismissal_date` —
  `suggest`
- Modify: `idoc/hr.py` — `apply_staff` через `sync_values` / `suggest_create` / `suggest_note` /
  `sweep_suggestions("idoc", seen)`; прибрати `_fills`, `_issues`, `write_checks`
- Modify: `pyproject.toml` — `required_grunt` = dev-версія develop з Task 7
- Test: `tests/test_sync.py::test_staff_reconcile` переписати

Відповідність (зі специфікації): K_DIFF → `suggest`; посада без запису `Position` з такою назвою
(через `norm`) → `suggest_note`; не працює в айДок → група (`status`="Звільнений",
`dismissal_date` якщо відома); працює, а картка «Звільнений» → Note; K_NO_CARD → `suggest_create`
(ПІБ, логін, відділ, посада, якщо є запис); K_AMBIGUOUS → Note без `ref_name` з іменами карток;
K_GONE → Note на картці; K_DEPT → Note на `Department` без `ref_name`. `source_key` — логін або
`dept-<id>`.

- [ ] **Step 1: тест** — та сама фікстура айДок, що зараз: перевіряє пропозиції замість рядків
  `IdocStaffCheck` для кожного з шести випадків; другий прогін без змін → кількість пропозицій
  та версій Employee не змінилась.
- [ ] **Step 2–4:** FAIL → реалізувати → PASS; `uv run ruff check .` у `apps/idoc`.
- [ ] **Step 5:** коміт `feat: staff reconciliation via change suggestions`.

### Task 9: видалити `IdocStaffCheck`

**Files (репо `apps/idoc`):**
- Delete: `idoc/doctypes/IdocStaffCheck/`
- Modify: `idoc/fixtures/00_menu.json` — прибрати пункт
- Test: `tests/test_sync.py` — без згадок `IdocStaffCheck`

- [ ] **Step 1:** на копії dev2 (`grunt db backup`, не `cp`) `grunt migrate --site <копія>` →
  перевірити, що DocType і пункт меню зникли, а таблиця прибрана. Якщо migrate лишає DocType із
  видаленим JSON — це прогалина ядра: виправити в ядрі окремим комітом у PR ядра (Task 7) і
  повторити.
- [ ] **Step 2:** `grep -rn IdocStaffCheck apps/idoc` → порожньо; тести айДок → PASS.
- [ ] **Step 3:** коміт `feat: drop IdocStaffCheck`; PR у `develop` айДок.
- 2026-12-06 — реалізовано кроки 1–9 (без комітів): ядро — worktree `change-suggestions`,
  айДок — worktree `idoc-suggestions`; `IdocStaffCheck` видалено (дозвіл власника). Відхилення від
  плану: Create приймається на сервері (документ створюється одразу); CHANGELOG не правився
  (генерує release); skill grunt-dev не оновлено (сховище зайняте). Фінальна рецензія — 4 виправлення.
  Відкладені дрібниці — див. нижче.

## Відкладене

- ~~Доступ до загального списку за правом читання DocType документа — Grunt#431~~ — 2026-12-07,
  гілка `feat/suggestions-access`: `access_from` + «All: read»; рядок лише з DocType (Create,
  пояснення до DocType) іде за доступом до DocType (`permissions/query.py::_followed`).
  Обмеження рядків цільового документа враховуються. Сайтове правило «Кадровик» на dev2
  після злиття прибрати (воно вже зайве).
- Приховані поля (`hidden_fields`) цільового DocType у загальному списку не фільтруються —
  окремий issue; форма (`list_for`) їх фільтрує. Зараз `hidden_fields` мають лише User/UserSession.
- 2026-12-07: лічильник звіту — `SyncResult.new`, `Suggested(name, new)`; айДок пише «нових N,
  відкритих M» (до того нічний прогін звітував «нових або оновлених 140» без жодної зміни).
