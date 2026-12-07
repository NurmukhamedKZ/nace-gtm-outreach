# T3 — Запуск системы и метрики

Контекст: `SPEC.md` («Архитектура», «Метрики для защиты», «Как масштабировать», «Reddit и Discord»). Пайплайн и дашборд уже в `main`. Режим остаётся **DRY-RUN**: никакой отправки сообщений, ни кода отправки.

## Инфраструктура (main уже создал)
- GitHub: приватный `NurmukhamedKZ/nace-gtm-outreach`, ветка `main`, `origin` настроен.
- Vercel: проект `nace-gtm-dashboard` (team `nurmukhamedkzs-projects`), привязан в корне репо (`.vercel/`).
- Turso через Vercel Marketplace (`tursocloud/database`, ресурс `nace-gtm-db`) — main провизионирует и подключит к проекту; имена env-переменных посмотри `vercel env ls` (вероятно `TURSO_DATABASE_URL`/`TURSO_AUTH_TOKEN`). Не создавай второй ресурс.
- Ключи — в `.env` в корне worktree (OPENROUTER_API_KEY с лимитом $10, NACE_API_KEY, REFERRAL_URL). Значения никогда не печатать.

## Что сделать

1. **Turso в пайплайне.** `pipeline/db.py` `connect()`: `libsql://…` + `DATABASE_AUTH_TOKEN` → Turso (пакет `libsql`, sqlite3-совместимый API; если не взлетит — скажи main), `file:` → как сейчас. Схема применяется при старте. Проверка: прогон `--no-llm --only seed --limit 5` в Turso.
2. **Vercel.** Root directory `web/` (через `vercel` CLI/API или `vercel.json`/`vercel.ts`), `pipeline/facts.yaml` должен попадать в бандл (Next.js `outputFileTracingIncludes` или копия при билде — что короче). Env (production): `DATABASE_URL`, `DATABASE_AUTH_TOKEN` (из Turso-переменных), `DASHBOARD_PASSWORD` (сгенерировать, сохранить в `.env` как `DASHBOARD_PASSWORD`, не печатать), `REFERRAL_URL`, `PUBLIC_BASE_URL` = прод-URL. `vercel deploy --prod`. Проверка: `/r/<token>` без пароля → 302 на рефералку и `click` в БД; `/` без пароля → 401, с паролем → 200.
3. **GitHub Actions** `.github/workflows/pipeline.yml`: `schedule: cron "0 */6 * * *"` + `workflow_dispatch`, `timeout-minutes: 45`, Python 3.12, `pip install -r pipeline/requirements.txt`, `python pipeline/run.py --limit 30`. Secrets: `OPENROUTER_API_KEY`, `NACE_API_KEY`, `DATABASE_URL`, `DATABASE_AUTH_TOKEN`, `PUBLIC_BASE_URL`, `GH_SEARCH_TOKEN` (main положит; в workflow → env `GH_TOKEN`). `concurrency` — не запускать два прогона одновременно. Проверка: `gh workflow run` → зелёный прогон, в Insights появился `pipeline_runs`.
4. **Метрики для отчёта** `pipeline/metrics.py`: печатает markdown-снимок из БД — воронка, precision/agreement по ручным меткам (та же формула, что в web Insights: fit = product != 'none' AND drex_fit >= 0.35), approval/edited, причины отказов, cost и latency на лид (среднее и сумма), разбивка по продуктам и по типам сигналов, число запусков cron. Тест на SQL метрик на маленькой фикстуре.
5. **Слепая оценка** `pipeline/export_blind.py N`: берёт N черновиков (email) и для тех же лидов baseline — обычный шаблон без персонализации (статичный текст «Hi {first_name}, check out Nace Drex…» с той же ссылкой) — перемешивает, пишет `blind_eval.csv` (id, text) и `blind_key.csv` (id, variant). Оценки 1–5 потом вносятся в CSV; `metrics.py --blind blind_eval_scored.csv` считает среднее по вариантам.
6. **README.md** (на русском): что это, архитектура (схема из SPEC), как запустить локально, где дашборд, режим DRY-RUN, разделы «Как масштабировать» и «Reddit и Discord» из SPEC (развернуть до абзаца на пункт), метрики и как их снять.

## Готово, когда
- В Turso идут данные, дашборд на Vercel открывается с паролем, `/r/` работает без пароля.
- Ручной `workflow_dispatch` прогон зелёный и дописал лидов в Turso; cron включён.
- `pytest pipeline` зелёный, `metrics.py` печатает снимок по Turso.
- Ничего не отправляет сообщений; режим в `settings` — `dry-run`.
- Ключи и пароль нигде не напечатаны и не закоммичены.
