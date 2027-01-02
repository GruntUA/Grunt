---
name: grunt-doctypes
description: Довідник по всіх типах полів, налаштуваннях DocType, layout (Tab/Section/Column), умовній логіці та advanced фічах Grunt фреймворку. Активується при створенні або редагуванні DocType.
---

# Grunt DocType — повний довідник полів і налаштувань

## Структура DocType.json

```json
{
  "name": "Invoice",
  "label": "Рахунок",
  "module": "billing",
  "autoname": "INV-.YYYY.-.####",
  "title_field": "title",
  "image_field": "photo",
  "search_fields": ["title", "client"],
  "track_changes": true,
  "default_view": "list",
  "fields": [ ... ],
  "status_field": "status",
  "status_indicators": [ ... ],
  "list_view": { ... },
  "form_view": { ... }
}
```

---

## Локальні зміни і файли додатка

Збереження DocType у desk міняє лише цей сайт — однаково на розробці й на проді. У JSON додатка
зміни потрапляють окремо: меню форми «Записати у файли додатка…» або
`grunt doctype export <Name> --to-app [--only fields.phone]`; потім файли комітять вручну.
`grunt doctype diff [Name]` показує зміни, `grunt doctype discard <Name>` скасовує.

- `grunt migrate` і `grunt doctype sync` зливають JSON із локальними змінами; якщо те саме змінено
  і там, і там — лишається значення сайту з позначкою.
- Відредагували JSON руками → `grunt doctype sync <Name>`, інакше запис у файли відмовить (409).
- Код: `grunt/metadata/layers.py` (різниця, злиття), `grunt/metadata/local_changes.py`.

---

## DocType — налаштування рівня документа

| Параметр | Тип | Опис |
|----------|-----|------|
| `name` | str | PascalCase, унікальний в системі |
| `label` | str | Назва в UI |
| `module` | str | Модуль додатку (snake_case) |
| `autoname` | str | Правило генерації `name` — див. grunt-naming |
| `naming_date_field` | str | Поле Date/Datetime, з якого беруться YYYY/MM/DD у назві (default: сьогодні за місцевим часом) — див. grunt-naming |
| `number_field`, `number_pattern`, `number_period`, `number_on_state`, `number_date_field` | str | Офіційний номер без пропусків, що дається при реєстрації — див. grunt-naming |
| `title_field` | str | Яке поле відображається як заголовок (default: `"name"`) |
| `image_field` | str | Поле Image/Attach для аватара в списку |
| `search_fields` | list[str] | Поля пошуку в списку й Link-полі (`name` і `title_field` — завжди); кожне слово запиту має знайтися в якомусь полі |
| `in_global_search` | bool | `false` — не індексувати для глобального пошуку Ctrl+K (службові записи, телеметрія, великі довідники). Default `true` |
| `track_changes` | bool | Зберігати версії документа (default: `true`) |
| `default_view` | str | `"list"` / `"kanban"` / `"calendar"` / `"tree"` / `"map"` |
| `is_child` | bool | Дочірня таблиця (для `Table` поля). Власних прав не має: рядок читається, коли читається батьківський документ; змінюється лише збереженням батька |
| `is_singleton` | bool | Єдиний екземпляр (для налаштувань) |
| `is_tree` | bool | Ієрархічна структура |
| `quick_entry` | bool | Діалог швидкого створення |
| `allow_duplicate` | bool | `false` — у формі немає «Дублювати». Default `true` |
| `grid_page_length` | int | Дочірній DocType: поле Table показує рядки сторінками по стільки (default 50, `0` — без сторінок) |
| `rows_threshold_for_grid_search` | int | Дочірній DocType: поле пошуку над таблицею, коли рядків більше (default 20, `0` — ніколи). Пошук — за показаними колонками |
| `email_append_to` | bool | Вхідна пошта може створювати документи (скринька з `append_to` = цей DocType); див. `docs/guide/email.md` |
| `sender_field` / `subject_field` | str | Куди записати адресу відправника / тему листа; на `sender_field` іде «Лист» з документа |
| `indexes` | list[list[str]] | Складені індекси: `[["reference_doctype", "reference_id"]]`; одне поле — `index` поля. Обмеження MySQL — як у `unique_together` нижче (стосуються й `unique`/`index` поля) |
| `unique_together` | list[list[str]] | Унікальність кількох полів разом: `[["employee", "year"]]` — одна відпустка на працівника й рік. Два й більше різних збережених полів (дочірня таблиця може додати `parent_doctype`/`parent_name`/`parent_field` — «унікально в межах документа»); одне поле — `unique` поля. Рядок, де хоч одне з полів порожнє, не перевіряється (на MySQL — лише NULL: індекс там не частковий, `''` — теж значення). На MySQL ще й: без довгого тексту/JSON (LongText, RichText, MultiSelect…) і ключ ≤ 3072 байт (VARCHAR = 4 байти на символ), тож «унікально в межах документа» з трьома `parent_*` там влазить лише з числом — інакше 422 при збереженні DocType. Те саме для кожного індексу таблиці: `unique`/`index` поля, `indexes`, неявні (Link, `modified_at`); Data з `max_length` 1000 (4000 байт) теж не проіндексується — зменште `max_length`. Sync відмовить додати, поки є дублікати (покаже їх); порушення при збереженні — 409 з мітками полів |
| `storage` | `"sql"` \| `"virtual"` | Де лежать документи: `sql` (типово) — таблиця DocType; `virtual` — без таблиці, документи дає сховище контролера, `store_class` (див. нижче). `meta.has_table` — `storage == "sql"` |

### Віртуальний DocType — сховище `VirtualStore`

Контролер — завжди `Document` (хуки й бізнес-логіка); де лежать документи, вирішує **сховище**
(`grunt.store`): за замовчуванням `SqlStore` (таблиця DocType), для віртуального — клас, який
контролер називає в `store_class`. Конвеєр (події, `validate`/`before_save`/…, права, workflow,
вебхуки, індекс пошуку) спільний для всіх сховищ.

```python
from grunt.document.base import Document
from grunt.query.query import Query, Sort
from grunt.store.base import DELETE, INSERT, UPDATE
from grunt.store.virtual import UnavailableError, VirtualStore


class ExternalCustomerStore(VirtualStore):
    capabilities = frozenset({INSERT, UPDATE, DELETE})  # без них — 405
    not_supported_message = None  # або N_("…") — текст 405
    search_fields = ("title",)  # None — name, title_field, search_fields DocType
    default_sort = Sort("title", descending=False)  # коли запитане поле в рядках відсутнє

    async def rows(self, query: Query) -> list[dict]:
        # Усі рядки джерела; фільтри, пошук, сортування, сторінки й ПРАВА (match, shares,
        # області ролей) застосовує VirtualStore — так само, як SQL. query — лише підказка
        # (grunt.store.virtual.equals(query, "period") — значення фільтра field=value).
        if not api.ready():
            raise UnavailableError(_("API недоступне"))  # порожній список з поясненням
        return await api.list_customers()

    async def get(self, name, *, expand=None):  # необов'язково; за замовчуванням — пошук у rows()
        return await api.get_customer(name)  # None → 404

    async def insert(self, doc, *, input, user):  # повертає збережений документ
        return await api.create_customer(doc)

    async def update(self, name, doc, *, before, input, user):
        # doc — збережений + зміни, before — до змін, input — лише подані значення
        return await self.output(await api.update_customer(name, doc))

    async def delete(self, name, *, before):
        await api.delete_customer(name)


class ExternalCustomer(Document):
    store_class = ExternalCustomerStore
```

- DocType з `"storage": "virtual"` без `store_class` — порожнє сховище: жодного документа, запис → 405.
- `update` повертає документ так, як його показує `output` (серіалізований).
- Гібрид «список з таблиці, документ — звідкись ще» (як `DocType`): `class DocTypeStore(SqlStore)`
  перевизначає `get`/`insert`/`update`/`delete`, `fetch`/`count` лишаються табличними.
- Що сховище вміє, — `capabilities` (`grunt.store`: `INSERT UPDATE DELETE AGGREGATE REFERENCES
  HISTORY BULK`); ядро відмовляє (405/400/422) замість падіння на відсутній таблиці.

---

## Layout: Tab → Section → Column

Поля `Tab`, `Section`, `Column` не зберігаються в БД — лише структурують форму.
Фронтенд парсить плаский масив `fields` у ієрархію `Tab > Section > [Column[]]`.

### Tab (вкладка)

```json
{ "fieldname": "tab_main", "label": "Основне", "fieldtype": "Tab", "icon": "info" }
```

- Все після `Tab` до наступного `Tab` — в цій вкладці
- Без `Tab` — одна неявна вкладка
- `icon` — назва Lucide іконки (lowercase: `"user"`, `"file-text"`, `"settings"`)

### Section (розділ)

```json
{ "fieldname": "sec_details", "label": "Деталі", "fieldtype": "Section", "collapsible": true }
```

- Групує поля в рамках вкладки
- `collapsible: true` — можна згорнути/розгорнути; стартує згорнутою, якщо всі поля в ній порожні
- `depends_on` на Section приховує весь розділ, на Tab — всю вкладку

### Column (колонка)

```json
{ "fieldname": "col_left",  "fieldtype": "Column" }
{ "fieldname": "col_right", "fieldtype": "Column" }
```

- Перший `Column` у розділі розбиває на дві колонки (ліва / права)
- Кожен наступний `Column` додає ще одну колонку (максимум 4)
- Колонки складаються в одну за шириною самого розділу (container query), а не
  вікна: 2 колонки — від `@lg`, 3 — від `@3xl`, 4 — від `@4xl`

### Ширина: `columns` (у дванадцятих, 1–12, за замовчуванням 12)

- **На `Column`** — частка розділу: `8` + `4` → дві третини й третина.
  Колонки без `columns` ділять решту порівну; якщо ширини не задано ніде —
  колонки рівні. Колонки з шириною стоять поруч лише з порогу (2 — `@lg`,
  3 — `@3xl`, 4 — `@4xl`), нижче — одна під одною
- **На будь-якому іншому полі** — частка своєї колонки: поля з `6` + `6` чи
  `4` + `4` + `4` стають в один рядок і переносяться, як слова. Поле без
  `columns` займає весь рядок. Вужча за ~24rem колонка показує всі поля на
  всю ширину
- Приховане поле (`depends_on`, `hidden`) місця в рядку не займає
- У Studio: ширина поля — у властивостях поля («Ширина»), ширина колонки —
  перемикач над колонкою на полотні розділу

```json
{ "fieldname": "agent_file", "fieldtype": "Attach", "columns": 8 },
{ "fieldname": "file_size",  "fieldtype": "Int", "options": "Bytes", "columns": 4 },
{ "fieldname": "checksum",   "fieldtype": "Data" }
```

Часто ширини полів у одній колонці дають кращий результат, ніж кілька
`Column`: пари «назва — значення» лишаються в одному рядку, а довге поле
(sha256, Code, LongText) без `columns` займає всю ширину. Розділ без
`label` (`"label": ""`) не має заголовка — зручно, щоб після `Column`
продовжити на всю ширину.

### Типовий патерн форми

```json
[
  { "fieldname": "tab_main",    "label": "Основне",    "fieldtype": "Tab", "icon": "file-text" },

  { "fieldname": "sec_header",  "label": "",            "fieldtype": "Section" },
  { "fieldname": "title",       "label": "Назва",       "fieldtype": "Data",   "required": true, "bold": true },

  { "fieldname": "sec_info",    "label": "Деталі",      "fieldtype": "Section" },
  { "fieldname": "col_a",       "fieldtype": "Column" },
  { "fieldname": "status",      "label": "Статус",      "fieldtype": "Select" },
  { "fieldname": "date",        "label": "Дата",        "fieldtype": "Date" },
  { "fieldname": "col_b",       "fieldtype": "Column" },
  { "fieldname": "amount",      "label": "Сума",        "fieldtype": "Float" },
  { "fieldname": "currency",    "label": "Валюта",      "fieldtype": "Select" },

  { "fieldname": "tab_extra",   "label": "Додатково",   "fieldtype": "Tab", "icon": "settings" },
  { "fieldname": "notes",       "label": "Примітки",    "fieldtype": "LongText" }
]
```

---

## Всі типи полів (fieldtype)

### Текст

| fieldtype | БД | Опис |
|-----------|----|------|
| `Data` | String(`max_length`, 255) | Короткий текст, 1 рядок. `options` — автопідказки (по одній на рядок), значення будь-яке |
| `LongText` | Text | Довгий текст, багаторядковий textarea |
| `RichText` | Text | HTML-редактор з форматуванням |
| `HTMLView` | Text | Розмітка, яку формує сервер (зведена таблиця, звіт): у формі рендериться як HTML, не редагується. Санітизується при кожному записі (і через `set_value`). Значення екрануйте `html.escape` |
| `Code` | Text | Код з підсвічуванням; мова в `options`: `json` / `python` / `sql` / `html` / `css` / `js` |

### Числа

| fieldtype | БД | Опис |
|-----------|----|------|
| `Int` | Integer | Ціле число; з `"options": "Bytes"` — розмір у байтах, показується як `1.4 MB` (у списку й у формі; точне число — в підказці) |
| `Float` | Double | Дробове число; `precision` — знаків після коми (показ і округлення при збереженні) |
| `Percent` | Double | Відсоток, відображається з `%`; `precision` — як у Float |
| `Duration` | Float(6) | Тривалість (год/хв) |
| `Rating` | Float(2) | Зірки від 1 до `max_value` (типово 5) |
| `Currency` | Numeric(18, precision) | Сума; `precision` типово 2 (зміна = зміна колонки в Postgres); `options` — валюта (Link-поле або ISO-код) |

**Округлення.** Значення з `precision` округлюються при збереженні через `Decimal` (не float:
`1.005` → `1.01`) способом із `SystemSettings.rounding_method`: `Half up` (комерційне, типово) або
`Half even` (банківське). Форма округлює так само (`frontend/src/core/numbers.ts`).

### Дата/час

| fieldtype | БД | Опис |
|-----------|----|------|
| `Date` | Date | Лише дата |
| `Time` | Time | Лише час |
| `Datetime` | DateTime(tz) | Дата + час з timezone |

### Вибір

| fieldtype | БД | Опис |
|-----------|----|------|
| `Check` | Boolean | Чекбокс |
| `Select` | String(100) | Список опцій; `options`: рядки через `\n` |
| `MultiSelect` | JSON | Множинний вибір |
| `Color` | String(20) | Палітра кольорів |

```json
{ "fieldtype": "Select", "options": "Чернетка\nПідписано\nВідправлено" }
```

`"translatable": true` (Select / MultiSelect) — підписи опцій перекладаються (msgctxt `select:<DocType>.<field>`), а в БД зберігається незмінне значення: схема віддає `option_labels` {значення: підпис}. Вмикати для людських слів (`Open\nClosed`, `Low\nHigh`); технічні коди (fieldtype, кольори, події) — без прапорця, вони не перекладаються взагалі.

```json
{ "fieldtype": "Select", "options": "Open\nIn Progress\nClosed", "translatable": true }
```

`"sort_options": true` (Select / MultiSelect) — варіанти показуються за абеткою підписів (з перекладом, за мовою користувача), а не в порядку `options`.

### Посилання

| fieldtype | БД | Опис |
|-----------|----|------|
| `Link` | String(255) | FK на інший DocType; `options`: назва DocType |
| `DynamicLink` | String(255) | Посилання на довільний DocType (визначається полем) |
| `MultiLink` | — | М2М, не фізичне поле |

```json
{ "fieldtype": "Link", "options": "Employee" }
{ "fieldtype": "Link", "options": "Employee", "link_filters": "{\"status\": \"Працює\"}" }
```

`"on_delete"` на Link / MultiLink — що буде, коли видаляють документ, на який поле посилається:
`restrict` (заборонити), `clear` (очистити поле; не для обов'язкового), `cascade` (видалити й цей
документ, у дочірній таблиці — лише рядок; не для MultiLink), `ask` (обирає той, хто видаляє; з коду —
`link_actions={"Task.project": "clear"}`). Без значення посилання лишається. Не писати такі перевірки
в `before_delete` (docs/guide/link-on-delete.md).

Контакти й адреси кількох документів — не поля `phone`/`email`/`address` у кожному DocType, а
`Contact` / `Address` з таблицею `links`; на пов'язаному DocType — рядок `links` (DocTypeLink)
`{"link_doctype": "Contact", "link_fieldname": "link_name", "parent_doctype": "LinkedDocument",
"table_fieldname": "links"}`, і панель «Зв'язки» показує їх; формат адреси —
`Country.address_template` (docs/guide/contacts-addresses.md).

`"ignore_scope": true` на Link — вільне посилання, а не область: роль з областю на цей DocType
(рядок `UserRole` зі `scope_doctype`) це поле не дивиться. Потрібно, коли кілька Link на той самий
DocType, а місце документа в області задає лише одне (у листа «відділ реєстрації» — так,
«відділ-відправник» — ні). Колишня назва `ignore_user_permissions` читається так само.

### Файли та медіа

| fieldtype | БД | Опис |
|-----------|----|------|
| `Attach` | String(500) | Файл (PDF, DOCX тощо); дозволені типи — нижче |
| `Image` | String(500) | Зображення; відображається як прев'ю |
| `Icon` | String | Вибір Lucide іконки |
| `Signature` | Text | Електронний підпис (canvas) |

**Які файли можна прикріпити.** Перелік задає адмін сайту в «Системні
налаштування → Файли → Дозволені типи файлів» (`SystemSettings.allowed_file_types`,
дефолт — зображення, PDF, офісні документи, text/csv/json, zip, підписи/сертифікати):
MIME-типи або розширення (`.exe`), по одному на рядок чи через кому.
Розширення звіряється з іменем файлу, бо браузер шле `.exe` то як
`application/x-msdownload`, то як `application/octet-stream`. Серверний код
перевіряє тип через `await files.validate_file_type(content_type, filename)`
(його ж викликає `files.store`). Файли завжди віддаються як завантаження.

**Публічні чи приватні.** Файл документа приватний (читається з правом на документ,
за підписаним посиланням). `public_attachments: true` у DocType — вкладення публічні
за замовчуванням (вміст сайту: обкладинки, зображення сторінок).
`force_private_attachments: true` — вкладення **завжди** приватні: `upload(is_public=True)`
тихо зберігає приватний файл, а зробити файл документа публічним потім не можна
(особові справи, звернення); сторінка сайту з `public_attachments`, що посилається на
такий файл, його не публікує. Файли, які вже були публічними до ввімкнення прапорця,
такими й лишаються — адміністратор робить їх приватними окремо. Обидва прапорці разом
DocType не приймає.
`"make_attachment_public": true` на полі Attach / Image — файли саме цього поля публічні
(обкладинка новини), а решта вкладень документа лишаються приватними. Публікує збереження
документа (з `is_published_field` — лише опублікованого); `force_private_attachments`
сильніший — прапорець ігнорується.

**Хто прикріплює.** Прив'язати файл до збереженого документа (`File.attached_to_*`)
може лише той, хто має право **запису** в документ, хоч через `upload`, хоч через
`save_doc("File", …)`, хоч зі скрипту (`File.before_save` →
`grunt.storage.attachments.require_attach_access`). Документ має існувати.
Завантаження без id (форма ще не збережена) прив'язує збереження.

**Швидке завантаження** — `"quick_upload": true` на полі Attach / Image / RichText.
Поле не відкриває провідник, а показує меню джерел: з комп'ютера, з камери, за
посиланням, «З моїх файлів…»; файл можна й перетягнути на поле. У RichText так
працюють блоки «Файли», «Галерея», «Попередній перегляд файлу», «Посилання на
файл», а вставлені / перетягнуті зображення теж лягають у папку вкладень.
Вмикати за умовою — клієнтським скриптом:
`frm.set_df_property('content', 'quick_upload', умова)`. Папку не обирають: файл
потрапляє в `Мої файли / Вкладення / <DocType> / <назва документа>` того, хто
завантажив (у його квоту). Сервер: `upload(..., auto_folder=True)` /
`upload_from_url(..., auto_folder=True)`. Папки DocType і документа знаходяться за
`FileFolder.reference_doctype` / `reference_id`, а не за назвою, тож перейменувати
чи перенести їх можна. Для ще не збереженого документа файл чекає в папці DocType
і переїжджає в папку документа при збереженні.

**Файли документа** — пункт «Файли» в меню «⋯» форми (`frm.show_files()`, id дії
`files`): усі файли документа, додати (ті самі джерела), відкріпити
(`File.detach`, право запису; файл лишається в папці того, хто завантажив) і
прикріпити власний вільний файл з бібліотеки (`File.attach`). Файл, що стоїть у
полі, не відкріплюється: його прибирають очищенням поля.

### Структуровані дані

| fieldtype | БД | Опис |
|-----------|----|------|
| `Table` | — | Дочірня таблиця; `options`: ім'я child DocType |
| `JSON` | JSON | Вільна JSON структура |

```json
{ "fieldtype": "Table", "options": "InvoiceLine" }
```

### Спеціальні

| fieldtype | БД | Опис |
|-----------|----|------|
| `Button` | — | Кнопка-дія |
| `Geolocation` | JSON | Координати (карта) |
| `BarCode` | String(255) | Штрихкод |

---

## Властивості поля (DocField)

### Обов'язкові

```json
{ "fieldname": "title", "label": "Назва", "fieldtype": "Data" }
```

### Відображення в списку

```json
{ "in_list_view": true, "bold": true }
```

`appearance` — інший вигляд поля з тими самими даними: Select `radio`/`buttons`, Check `switch`/`yes_no`, Rating `numbers`/`smileys`, Int/Float/Percent `slider` (потрібні `min_value` і `max_value`), з додатка `<app>/<name>`. Докладно: `docs/guide/field-appearances.md`.

`bold: true` виділяє жирним в списку — використовуй для головного поля (title, number).

`"report_hide": true` — поле не пропонується при виборі колонок списку, звіту й конструктора звітів (технічні значення: хеші, зовнішні id). Читати й фільтрувати його можна.

### Валідація

```json
{
  "required": true,
  "unique": true,
  "min_value": 0,
  "max_value": 100,
  "min_length": 3,
  "max_length": 200,
  "regex": "^[A-Z]{3}-\\d{4}$",
  "validation_message": "Код — три латинські літери, дефіс і чотири цифри"
}
```

Дати (`Date` / `Datetime`) — межі `min_date` / `max_date`: ISO-дата або день відносно сьогодні (`today`, `today-30`, `today+7`), напр. дата народження `"max_date": "today"`.

Правила перевіряє сервер (`grunt/document/validation.py`) і форма до збереження (`fieldValueError` у `useTableCell.ts`, ті самі правила і для клітинок таблиць). `regex` прив'язаний до початку значення, як `re.match`; кінець фіксуйте `$`. `validation_message` замінює стандартні повідомлення валідатора (`validator`), про довжину, формат і діапазон (не про обов'язковість). У Studio — розділ «Валідація»: готові формати (ЄДРПОУ, РНОКПП, IBAN, телефон…) і перевірка зразка.

### Доступ

```json
{ "read_only": true }
{ "hidden": true }
{ "index": true }
```

`index: true` — додає DB індекс. Використовуй для полів що фільтруються або сортуються часто.

### Копіювання і незмінність

```json
{ "no_copy": true }
{ "set_only_once": true }
```

- `no_copy` — поле не переноситься при «Дублювати» і `grunt.copy_doc` (і в рядках дочірніх таблиць). Для реєстраційних номерів, дат, унікальних кодів. `unique` і поле назви автоматично **не** виключаються.
- `set_only_once` — після збереження з непорожнім значенням поле стає лише для читання; сервер теж відхиляє зміну (403), і в `save_doc`, і в `set_value`. Внутрішній системний користувач (імпорт, фікстури, міграції) може змінювати.

### Друк

```json
{ "print_hide": true }
{ "print_hide_if_no_value": true }
```

Стандартний друк (`grunt/print/layout.py`, без власної PrintFormat) повторює макет форми: вкладки, секції, колонки, дочірні таблиці з колонками `in_list_view`; значення форматує сервер (назва Link, переклад Select, `precision`, дати сайту). Не друкуються `hidden`, паролі, JSON і порожні значення.

- `print_hide` — поле не друкується.
- `print_hide_if_no_value` — не друкується ще й нуль / знятий прапорець.
- `print_width` — ширина колонки поля в друкованій дочірній таблиці, CSS-довжина: `"30%"`, `"40mm"` (інше DocType не приймає). Порожньо — таблиця ділить ширину сама.
- `depends_on` під час друку не обчислюється (умова лише форми).
- Власна PrintFormat може взяти той самий макет: `{% from "print_macros.html" import print_styles, render_layout %}` … `{{ render_layout(layout) }}`.

### Значення за замовчуванням

```json
{ "default": "Чернетка" }
{ "default": "Today" }
{ "default": "1" }
```

`"Today"` — спеціальне значення для `Date`, підставляє поточну дату.

`"remember_last_selected_value": true` — новий документ починається зі значення, яке цей користувач зберіг у полі минулого разу (у браузері, на користувача). Поле з `default` бере `default`. Для Link «організація», «склад», що рідко змінюються під час введення.

### Допоміжний текст

```json
{ "description": "Заповнюється автоматично при збереженні" }
{ "placeholder": "Введіть ЄДРПОУ..." }
{ "documentation_url": "https://zakon.rada.gov.ua/..." }
```

`documentation_url` — іконка-посилання на довідку біля підпису поля (лише http/https).

### Швидкий перегляд і фільтри

```json
{
  "in_filter": true,
  "in_quick_entry": true,
  "in_quick_filter": true
}
```

---

## Умовна логіка

### `depends_on` — умова видимості

Вираз JavaScript з префіксом `eval:` (доступна змінна `doc`) або просто ім'я поля —
тоді умова «поле заповнене/увімкнене».

```json
{ "depends_on": "has_discount" }
{ "depends_on": "eval: doc.order_type === 'Відпустка'" }
{ "depends_on": "eval: doc.has_discount" }
{ "depends_on": "eval: doc.amount > 0 && doc.status !== 'Скасовано'" }
```

Якщо вираз = `false` — поле (або Section) зникає з форми.

### `mandatory_depends_on` — умовна обов'язковість

```json
{ "mandatory_depends_on": "eval: doc.type === 'Юридична особа'" }
```

Поле стає обов'язковим лише якщо умова виконується і поле показане (`depends_on`).

### Погодження кількома людьми

Перехід workflow з `approvers_field` (шлях до користувача: `approvers.user`, `manager.user_id`) чекає на
людей, названих у документі; `approvals_needed` — скільки їх треба (0 — усі), `is_rejection` — відмова (досить однієї людини). Для списку є дочірній
DocType `Approver`. Не робіть власних полів «Погодив»: `docs/guide/workflow.md`, «Several approvers».

### `required_on_final` — обов'язкове до фінального стану workflow

```json
{ "fieldname": "resolution", "fieldtype": "Text", "required_on_final": true }
```

Довгу форму можна зберігати частинами: поле може бути порожнім, доки документ не переходить у
стан workflow з `is_final`. Перехід туди (кнопка, `on_edit`, створення одразу у фінальному
стані) сервер відхиляє з 422 (`fieldname: повідомлення`), доки поле порожнє; рядки дочірніх
таблиць так само, а поле-таблиця чи MultiLink з прапорцем вимагає хоча б один рядок. У
фінальному стані заповнене поле не можна очистити, а доданий рядок має бути повним; поле чи
рядок, збережені порожніми, можуть такими лишитися (документи, закриті до появи прапорця,
редагуються з форми). Перевіряє сервер
для всіх, зокрема системного користувача; пропускає лише `ignore_required` (імпорт). У формі —
сіра зірочка, у фінальному стані поле стає обов'язковим. Без активного workflow прапорець
нічого не робить.

### `read_only_depends_on` — умовне «лише читання»

```json
{ "read_only_depends_on": "eval: doc.status === 'Погоджено'" }
{ "read_only_depends_on": "eval: !doc.__islocal && doc.status === 'Погоджено'" }
```

Поле стає лише для читання, поки умова виконується. `doc.__islocal` — документ ще не збережено
(немає `created_at`; введена вручну назва ознакою збереження не є).

`mandatory_depends_on` і `read_only_depends_on` перевіряються **лише у формі** — сервер їх не
перевіряє (для захисту на сервері — `set_only_once`, `readonly_fields` у правах, `validate`
контролера). Порожня умова або вираз із помилкою = `false` (на відміну від `depends_on`, де
помилка лишає поле видимим).

---

## Авто-обчислення

### `formula` — обчислювальне поле (Python, при збереженні)

Вираз виконується на backend при кожному `save`. Контекст: всі поля документа як змінні.

```json
{
  "fieldname": "total",
  "fieldtype": "Float",
  "formula": "qty * unit_price",
  "read_only": true
}
```

```json
{ "formula": "price * qty * (1 - discount / 100) if discount else price * qty" }
{ "formula": "round(amount * vat_rate / 100, 2)" }
```

Доступні: `abs, round, min, max, sum, len, str, int, float, bool`. Без імпортів.

### `read_formula` + `is_virtual` — віртуальне поле (Python, при читанні)

Поле не зберігається в БД. Обчислюється кожен раз при отриманні документа.

```json
{
  "fieldname": "full_name",
  "fieldtype": "Data",
  "is_virtual": true,
  "read_formula": "f\"{last_name} {first_name} {middle_name or ''}\".strip()"
}
```

### `fetch_from` — автозаповнення з пов'язаного документа

Формат: `link_field.field_name_in_linked_doctype`.

```json
{ "fieldname": "employee_position", "fieldtype": "Data", "fetch_from": "employee.position", "read_only": true }
```

При зміні поля `employee` (Link) — автоматично підтягується `position` з Employee.

`"fetch_if_empty": true` — поле заповнюється лише порожнім: значення, що вже є (введене вручну чи підтягнуте раніше), зміна Link не перезаписує, а очищення Link не стирає. І у формі, і на сервері.

### `aggregate_function` — агрегація з дочірньої таблиці

```json
{
  "fieldname": "total_amount",
  "fieldtype": "Float",
  "label": "Загальна сума",
  "aggregate_function": "sum",
  "aggregate_table": "items",
  "aggregate_field": "amount",
  "read_only": true
}
```

| `aggregate_function` | Опис |
|----------------------|------|
| `sum` | Сума значень |
| `count` | Кількість рядків |
| `avg` | Середнє |
| `min` / `max` | Мінімум / максимум |

`aggregate_table` — `fieldname` поля типу `Table`. `aggregate_field` — поле в child DocType.

---

## Статуси: status_field + status_indicators

Select-поле статусу показується кольоровим бейджем з іконкою (список, шапка форми,
бічна панель, канбан, експорт у HTML).

```json
{
  "status_field": "status",
  "status_indicators": [
    { "value": "Чернетка",    "color": "secondary", "icon": "pencil-line"  },
    { "value": "На розгляді", "color": "info",      "icon": "loader"       },
    { "value": "Активний",    "color": "success",   "icon": "circle-check" },
    { "value": "Призупинено", "color": "warn",      "icon": "circle-pause" },
    { "value": "Скасовано",   "color": "danger",    "icon": "circle-x"     }
  ]
}
```

- `status_field` — fieldname Select-поля (будь-яке, напр. `list_status`); без нього
  бейдж береться з поля `status`.
- `value` — точне значення опції; `label` — інший підпис (перекладається, як і `value`).
- Кольори (`StatusIndicator.color`): `secondary` (сірий, за замовчуванням), `info` (синій),
  `success` (зелений), `warn` (жовтий), `danger` (червоний), `contrast`. Старі назви
  `gray`/`blue`/`green`/`yellow`/`orange`/`red`/`purple`/`pink` теж працюють.
- Іконки — Lucide (lowercase, дефіс): `circle`, `circle-check`, `circle-x`, `loader`,
  `pencil-line`, `archive`, `eye-off`, `circle-slash`, `shield`.
- Бейдж малюється для Select; для «Активний/Неактивний» з бейджем — Select, не Check.

---

## Налаштування відображень

### list_view

```json
{
  "list_view": {
    "fields": ["title", "status", "date"],
    "sort_by": "date",
    "sort_order": "desc",
    "default_filters": { "status__ne": "Архів" },
    "fast_filters": [
      { "fieldname": "status", "label": "Статус" }
    ]
  }
}
```

### form_view

```json
{
  "form_view": {
    "layout": "wide"
  }
}
```

`layout`: `"standard"` (default) / `"compact"` / `"wide"`.

### kanban_view

```json
{
  "kanban_view": {
    "column_field": "status",
    "title_field": "title",
    "color_field": "priority"
  }
}
```

### calendar_view

```json
{
  "calendar_view": {
    "field": "start_date",
    "end_field": "end_date",
    "title_field": "title"
  }
}
```

---

## Типові патерни

### Ідентифікатор + статус (шапка)

```json
[
  { "fieldname": "number",  "label": "Номер",  "fieldtype": "Data",   "read_only": true, "bold": true, "in_list_view": true },
  { "fieldname": "date",    "label": "Дата",   "fieldtype": "Date",   "required": true,  "default": "Today", "in_list_view": true },
  { "fieldname": "col_h",   "fieldtype": "Column" },
  { "fieldname": "status",  "label": "Статус", "fieldtype": "Select", "required": true,  "default": "Чернетка", "in_list_view": true, "in_filter": true }
]
```

### Сума + ПДВ + разом (formula)

```json
[
  { "fieldname": "amount",     "label": "Сума",  "fieldtype": "Float", "required": true },
  { "fieldname": "vat_rate",   "label": "ПДВ %", "fieldtype": "Float", "default": 20 },
  { "fieldname": "vat_amount", "label": "ПДВ",   "fieldtype": "Float", "formula": "round(amount * vat_rate / 100, 2)", "read_only": true },
  { "fieldname": "total",      "label": "Разом", "fieldtype": "Float", "formula": "amount + vat_amount", "read_only": true, "bold": true }
]
```

### Умовний блок (depends_on)

```json
[
  { "fieldname": "is_legal_entity", "label": "Юридична особа", "fieldtype": "Check" },
  { "fieldname": "sec_legal",       "label": "Реквізити",      "fieldtype": "Section", "depends_on": "eval: doc.is_legal_entity" },
  { "fieldname": "edrpou",          "label": "ЄДРПОУ",         "fieldtype": "Data", "mandatory_depends_on": "eval: doc.is_legal_entity" },
  { "fieldname": "iban",            "label": "IBAN",            "fieldtype": "Data" }
]
```

### Таблиця з агрегацією

```json
[
  { "fieldname": "items",        "label": "Позиції",       "fieldtype": "Table", "options": "InvoiceLine" },
  { "fieldname": "total_amount", "label": "Загальна сума", "fieldtype": "Float",
    "aggregate_function": "sum", "aggregate_table": "items", "aggregate_field": "line_total",
    "read_only": true, "bold": true }
]
```
