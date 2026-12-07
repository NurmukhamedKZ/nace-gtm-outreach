# T1 — Пайплайн (`pipeline/`, Python)

Контекст: `SPEC.md` (разделы «Пайплайн», «Drex: выбор продукта», «signals.yaml», «Правила для черновиков»). Контракт: `db/schema.sql`, `pipeline/facts.yaml` — не менять без main.

## Что сделать

Один запуск `python pipeline/run.py` = discover → filter → enrich → score → evidence → draft, всё пишет в БД по `db/schema.sql`. Повторный запуск обрабатывает только новое.

Файлы (ориентир, не догма): `run.py` (оркестрация и CLI), `github.py`, `drex.py`, `llm.py` (OpenRouter), `db.py`, `signals.yaml`, `tests/`. Зависимости в `pipeline/requirements.txt`, держать минимум (`httpx`, `pyyaml`, `pytest`).

### БД
- `DATABASE_URL`, по умолчанию `file:local.db`. Сейчас — stdlib `sqlite3` для `file:`; поддержку Turso добавит T3 (в `db.py` одна функция `connect()`, чтобы потом поменять в одном месте).
- При старте применяет `db/schema.sql` (он идемпотентный).

### signals.yaml
- Полный каталог из таблицы `SPEC.md` (все продукты, S/M/W, `stargazers_of`), плюс `seed_repos: [BerriAI/litellm, infiniflow/ragflow, ClickHouse/ClickHouse]`, `negative` (паттерны исключения), `exclude_owners` (nace-ai и конкуренты).

### discover (GitHub REST, токен `GH_TOKEN`, иначе `gh auth token`)
- **seed_repos:** открытые PR и issues, обновлённые за 60 дней и после курсора. Для PR — файлы и патч: совпадения с S/M паттернами → сигнал `kind=pr`, `login`=автор PR. Issues — W-фразы в заголовке и теле → `kind=issue`.
- **code search:** запросы из S (`<pkg> filename:requirements.txt` / `pyproject.toml` / `package.json`) и M (строковые паттерны). Результат → сигнал `kind=dependency|code`. `login`: владелец репо, если это пользователь; для организации — автор последнего коммита в этот файл (`GET /repos/{r}/commits?path=…&per_page=1`).
- **stargazers:** последние 100 для каждого `stargazers_of` → `kind=stargazer` (сила W), только если у человека есть свой активный репо — иначе пропуск.
- Лимиты (проверены): code search 10/мин, search 30/мин, core 5000/ч. Соблюдай паузами; на 403/429 со `retry-after`/`x-ratelimit-reset` — ждать, а не падать. Ограничители: `--max-queries`, `--limit` (сколько лидов довести до черновика за запуск, по умолчанию 30).
- Курсоры в `cursors`, upsert сигналов по `UNIQUE(repo, kind, ref)`.

### filter
Форки, архивные, `pushed_at` старше 60 дней, `negative` в имени/описании репо, `exclude_owners`, боты (`[bot]`, dependabot, renovate), всё из `suppression`, люди с `contacted_at` < 90 дней. Покрыть тестом.

### enrich
Профиль (`name, email, company, blog, twitter_username, followers`). Компания: `company` → домен корпоративного email (не gmail/outlook/yahoo/hotmail/icloud/proton/qq/163) → первая публичная org. Email коммита (`/commits/{sha}` → `commit.author.email`, или `.patch`) — **только для лидов, прошедших score**, `@users.noreply.github.com` отбрасывать.

### score (формулы — SPEC.md)
- Сигналы человека группируются в один лид (`leads.login` уникален); лид берёт репо лучшего сигнала. `score_breakdown` пишется JSON.
- **Drex:** `POST https://console.nace.ai/v1/systemone`, `Authorization: Bearer $NACE_API_KEY`, тело как в SPEC.md (вопросы `product` choice и `worth_contacting` noul). Формат ответа сверь с https://console.nace.ai/docs (choice → `choice`, `confidence`, `probabilities`; noul → P(true)) и сохрани записанный ответ в `tests/fixtures/` для теста. Стоимость: `usage.input_tokens × $0.04 / 1M`.
- **Нет `NACE_API_KEY`** → тот же вопрос задаётся Haiku через OpenRouter с тем же форматом результата, `drex_raw.source = "haiku-fallback"`. Отчёт должен честно показывать, кто скорил.
- `none` или `drex_fit < 0.35` → `status='skipped'`, дальше не идём. `channel`: `github`, если лучший сигнал — issue/discussion в репо со звёздами ≥ 500, иначе `email`; email нет и канал `email` → `skipped` с причиной в `drex_raw.skip_reason`.
- `token`: `secrets.token_urlsafe(8)`.

### evidence (Haiku) и draft (Sonnet)
- OpenRouter `https://openrouter.ai/api/v1/chat/completions`, `OPENROUTER_API_KEY`, модели `anthropic/claude-haiku-5.5` и `anthropic/claude-sonnet-5.5`, `usage: {include: true}` → стоимость в `drafts.cost_usd`/`leads.cost_usd`, время — в `latency_ms`.
- Haiku: по снипетам сигналов и фрагменту файла/диффа → 1–3 evidence `{id, file, line, quote, url, why_relevant}` (JSON).
- Sonnet: промпт = активный шаблон из `templates` (сначала `product` = продукт лида, иначе `'*'`) с подставленными `{product}`, `{link}`, плюс блоки EVIDENCE и FACTS (из `facts.yaml`). Ответ — JSON `{subject, body, claims}`; `claims[].quote` — точная подстрока `body`, `source` — `evidence:<id>` или `fact:<key>`.
- Ссылка: `{PUBLIC_BASE_URL}/r/{token}`, `PUBLIC_BASE_URL` по умолчанию `http://localhost:3000`.
- Проверка: claim, которого нет в body, или неизвестный `fact:` ключ — выкинуть; число в body, которого нет ни в FACTS, ни в EVIDENCE, — одна перегенерация, потом сохранить как есть (ревьюер увидит). Покрыть тестом.
- Лид → `status='drafted'`.
- Suppression проверяется перед вызовом Sonnet.

### Запуск
- `pipeline_runs`: запись на запуск со `stats` и суммарной стоимостью; ошибка отдельного лида логируется и не роняет запуск, ошибка всего запуска пишется в `error`.
- CLI: `--limit N`, `--max-queries N`, `--no-llm` (останавливается после score; Drex/фолбэк тоже не вызывает, ставит `status='new'`), `--only seed|code|stars`.

## Готово, когда
- `pytest pipeline` зелёный: filter, группировка и формула score, разбор ответа Drex (фикстура), выбор шаблона, валидация claims, инкрементальность (второй прогон на тех же данных не создаёт дублей и не зовёт LLM).
- `python pipeline/run.py --no-llm --only seed --limit 10` на живом GitHub создаёт в `local.db` репо, людей, сигналы и лидов по LiteLLM и RAGFlow.
- Если в `.env` есть ключи — `python pipeline/run.py --limit 5` доводит лидов до черновиков; если ключей нет — скажи main, он проверит после.
