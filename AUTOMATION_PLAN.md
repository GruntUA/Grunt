# Automation, крок 2: wait-крок і пробний запуск (#313)

Крок 1 (trigger → condition → кроки) — #318, фікс умов timed-тригерів — #381.
Гілка: `feat/automation-wait-trial` → PR у develop. Реліз — окремо.

## Рішення

- Wait-крок `core.wait`: `amount` + `unit` (Minutes/Hours/Days) + `recheck_condition`
  (типово увімкнено). Runner обробляє його сам, handler не викликається.
- Паркування: `AutomationRun.status = Waiting`, `resume_at`, `resume_from`; outbox-повідомлення
  `resume_automation` з `due_at=resume_at`, payload — знімок решти кроків, chain, before, user.
- Продовження: claim `automation:resume:<run>:<idx>` проти подвійної доставки; run не `Waiting`
  → нічого; правило вимкнене/видалене → `Cancelled`; документа немає → `Skipped`;
  умова не виконується (при recheck) → `Skipped`. `ctx.steps` — з `output` записаних кроків.
- Скасування: дія на `AutomationRun` → `Cancelled`; рядок outbox лишається і стає no-op.
- Пробний запуск: `trial_run(automation, doc_name)` — той самий `_execute` зі спостерігачем
  (`runner.Observer`, реалізація в `trial.py`), звіт з `outbox.capture()`, `NotificationDelivery`
  і змін документа, наприкінці rollback усієї транзакції
  (savepoint не скидає `on_commit`). `StepType.trial_safe`; `core.doc_action` — `False`.
  Wait у пробі не чекає, лише перевіряє умову.

## Етапи

- [x] 1. `outbox.put(due_at=)` + тести
- [x] 2. Wait-крок: паркування, resume, claim, скасування, recheck + тести
- [x] 3. Пробний запуск: API, `trial_safe`, звіт + тести (нічого не лишається в БД/outbox)
- [x] 4. UI: діалог `grunt/AutomationTrial` (кнопка в Automation.js), Waiting/Cancelled у AutomationRun
- [ ] 5. PR у develop (після рев'ю власника; коміти робить він)

## Попутно

- Фікс ядра: `on_commit` виконував чергу на release SAVEPOINT (SQLAlchemy шле
  `after_commit` і для nested) - `grunt/db/commit.py`, тест у `test_on_commit.py`.
- `outbox.capture()` - список повідомлень, покладених у блоці (звіт проби).
- Записи кроку з savepoint, що відкотився, лишаються в черзі `on_commit` до коміту - не виправлено.
- Тестовий рушій (SQLite у пам'яті, одне з'єднання) - старий режим pysqlite: SAVEPOINT першим
  комітить на RELEASE; вирівняти з сайтом не можна (BEGIN двох сесій на одному з'єднанні).
- Retention AutomationRun 30 днів: payload несе рядки кроків, запуск продовжиться і без запису.

## Приклад на dev2

Automation `d9a2cfc5ad` «Вхідний лист: контроль взяття в роботу» (вимкнена) + Notification
`e0a47ab475` (виконавцю), `c9fee4d85d` (реєстратору). Проба на ВХ-2026-0022 - чисто.
Desk на dev2 - стара збірка dist (13.11): діалог проби з'явиться після `npm run build`.
