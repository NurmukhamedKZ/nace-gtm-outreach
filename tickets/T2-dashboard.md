# T2 — Дашборд (`web/`, Next.js)

Контекст: `SPEC.md` (разделы «Дашборд», «Метрики для защиты»). Контракт: `db/schema.sql` — не менять без main. Данные для разработки: `db/seed.sql` (фейковые лиды со всеми статусами, claims и evidence).

## Что сделать

`web/` — Next.js (свежий `create-next-app`, TypeScript, Tailwind, App Router, без src-шаблонов сверх нужного). Перед кодом прочитай доки Next.js в `web/node_modules/next/dist/docs/` по тому, что используешь (server actions, route handlers, middleware). БД — `@libsql/client` (`DATABASE_URL`, по умолчанию `file:../local.db`; тот же клиент потом пойдёт в Turso). Server Components + Server Actions, отдельный API-слой не нужен.

Локально: `sqlite3 local.db < db/schema.sql && sqlite3 local.db < db/seed.sql` в корне репо.

### Общее
- Шапка: навигация Inbox / Leads / Insights / Templates и **плашка режима DRY-RUN / LIVE** (из `settings.mode`), переключатель с подтверждением. Видна на всех экранах.
- **Basic auth** на всё, кроме `/r/*`: `DASHBOARD_PASSWORD` из env (нет переменной — без пароля, только локально).

### Inbox (главный экран, `/`)
- Очередь: лиды `status='drafted'` по убыванию `score`. Split view: слева список, в центре контекст, справа черновик.
- Контекст: репо и человек (компания, email и откуда он), сигналы лида (сила, ссылка, snippet), `score_breakdown` по множителям, ответ Drex (вероятности по продуктам, `worth_contacting`, пометка `haiku-fallback`, если есть), evidence со ссылками.
- Черновик: subject и body; **каждый `claims[].quote` подсвечен** в тексте, цвет по типу источника (evidence / fact), по наведению — источник (для evidence — quote и ссылка, для fact — ключ и текст из `../pipeline/facts.yaml`, если файл доступен).
- Клавиши: `j/k` — следующий/предыдущий, `a` — approve, `e` — редактировать (сохранение → `drafts.edited=1`, событие `edited`), `r` — reject с выбором причины одним кликом (enum из схемы), `1`/`0` — ручная метка `human_label`. Подсказка по клавишам на экране.
- Каждое действие пишет `events` и обновляет `leads.status`/`updated_at`.
- В режиме LIVE у одобренного: email — «Open in Gmail» (`https://mail.google.com/mail/?view=cm&to=…&su=…&body=…`), github — «Open thread» (`target_url`) + «Copy text»; затем «Mark sent» → `status='sent'`, `contacted_at`, событие `sent`. В DRY-RUN этих кнопок нет, вместо них «Mark sent (dry-run)», который пишет событие `sent` с `meta={"dry_run":true}` и не трогает `contacted_at`.

### Leads (`/leads`)
- Таблица всех лидов: логин, компания, репо, продукт, канал, score, drex_fit, статус, метка, стоимость. Фильтры по продукту, статусу, каналу; сортировка по score. Outbox — это фильтр `approved|sent`.
- Действия в строке: открыть в Inbox, «Mark replied» (событие `reply`, статус `replied`), «Suppress» (добавить email/login в `suppression`).

### Insights (`/insights`)
- Воронка: сигналы → лиды → не skipped → drafted → approved → sent → click → reply (числа и доля от предыдущего шага).
- **Precision** по ручным меткам: среди лидов с `human_label` — доля совпадений решения пайплайна (не skipped = «подходит») с меткой; отдельно число размеченных. Плюс confusion 2×2.
- Approval rate, доля отредактированных, причины отказов.
- Средняя и суммарная стоимость и время на лида; сравнение «~15 мин вручную».
- Разбивка по продуктам. Таблица `pipeline_runs`.
- Графики — простые CSS-бары, без библиотек.

### Templates (`/templates`)
- Список, создание, правка, вкл/выкл шаблонов (`product`, `channel`, `name`, `prompt`). Предпросмотр: промпт с подставленными `{product}` и `{link}` для выбранного реального лида (генерации в UI нет — её делает пайплайн).

### `/r/[token]`
- Есть лид с таким `token` → событие `click` (meta: user-agent, обрезанный) и 302 на `REFERRAL_URL` (по умолчанию `https://console.nace.ai`). Нет — 302 туда же без записи.

### UX
Плотный, спокойный интерфейс для работы с клавиатуры: моноширинный шрифт для кода и snippets, видимое состояние фокуса, пустые состояния («Очередь пуста — следующий запуск пайплайна в …»). Без анимаций ради анимаций.

## Готово, когда
- `npm run build` и `npx tsc --noEmit` в `web/` зелёные.
- На `local.db` из seed: все четыре экрана открываются; в Inbox работают все клавиши, подсветка claims, редактирование, reject с причиной, метки; переключение DRY-RUN/LIVE меняет кнопки; `/r/tk_demo_a1` пишет `click` и редиректит; Insights показывает воронку и precision по меткам.
