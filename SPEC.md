# Part 1: GitHub → Nace AI Outreach Engine (спека)

## Цель

Инструмент находит на GitHub разработчиков, у которых в коде **прямо сейчас** есть задача под один из продуктов Nace. Он выбирает, какой продукт им предложить, пишет персональное письмо или комментарий со ссылкой на конкретный код и ведёт всё через ревью в дашборде. Система работает сама 2–3 дня, и на защите показываем измеренные цифры, а не только демо.

Сюжет демо: «Ваш же Drex квалифицировал моих лидов: вот precision, цена одного лида и воронка».

## Принятые решения

| Тема | Решение |
|---|---|
| Режим | Сначала dry-run. Живой пилот на 20–30 писем, только если рекрутер разрешит |
| Отправка в live | Отправляет человек: кнопка «Open in Gmail» или «Open issue» с готовым текстом, затем «Mark sent». Автоматической отправки нет, о доставляемости не думаем |
| От чьего имени | От своего, тон разработчика, который пробовал Drex. Одна строка P.S. о проекте с Nace |
| Стек | Python-пайплайн в cron GitHub Actions (раз в 6 ч) → Turso (SQLite в облаке) ← Next.js на Vercel |
| LLM | Через OpenRouter: Haiku извлекает доказательства из кода, Sonnet пишет черновики |
| Drex (dogfooding) | Nace API `/v1/systemone`: выбор продукта и fit score для лида |
| Каналы MVP | Email и комментарий в GitHub issue/discussion. X/Twitter отложены |
| Контакты | Только публичное из GitHub: email из профиля, блог, email автора коммита (только для лидов, прошедших скоринг) |
| Атрибуция | `/r/<id>` → реферальная ссылка Nace. Ответы помечаем вручную. Детектор «Drex появился в коде» |
| Дедлайн | 5 дней |

## Архитектура

```
GitHub Actions (cron 0 */6 * * *)
  └─ pipeline/run.py
       discover → filter → enrich → score(Drex) → evidence(Haiku) → draft(Sonnet)
                                   │
                                Turso (libSQL)
                                   │
Vercel: web/ (Next.js App Router)
  /inbox  /leads  /insights  /templates   /r/[id] (лог клика + редирект)
```

Структура репозитория:

```
pipeline/        Python: run.py, github.py, drex.py, llm.py, db.py
pipeline/signals.yaml
pipeline/facts.yaml       fact sheet о Nace (единственный источник цифр для черновиков)
web/             Next.js
.github/workflows/pipeline.yml
```

## Пайплайн

1. **discover**
   - Стартовые репо (`litellm`, `ragflow`, `clickhouse`): открытые PR и issues за последние 60 дней, контрибьюторы.
   - Запросы из `signals.yaml` через GitHub code search и issue search, с учётом времени последнего запуска.
   - Stargazers соседних репо (RouteLLM, semantic-router, browser-use, llama-parse, docling): последние 100 на каждое.
2. **filter**
   - Убираем форки, архивные репо и репо без пушей больше 60 дней.
   - Срабатывание отрицательных сигналов: `tutorial|course|homework|awesome-|example|demo`, репо Nace и конкурентов, сами пакеты-источники.
   - Убираем ботов (`[bot]`, dependabot), всё из suppression и всех, с кем был контакт за последние 90 дней.
3. **enrich**: профиль (`company`, `email`, `blog`, followers). Компанию восстанавливаем так: `company`, затем домен из корпоративного email, затем публичные организации. Email коммита достаём через `.patch` и только для лидов, прошедших скоринг. Адреса `@users.noreply.github.com` отбрасываем.
4. **score**: `score = signal_sum × drex_fit × freshness × reach`
   - `signal_sum`: S=1.0, M=0.6, W=0.3, суммируются по всем сигналам лида.
   - `drex_fit`, `product`: ответ Drex (см. ниже).
   - `freshness`: 1.0 при активности не старше 7 дней, затем линейно до 0.3 к 60 дням.
   - `reach`: log от звёзд и подписчиков. Репо организации даёт бонус. Канал зависит от охвата: популярным репо пишем в issue/discussion, у личных только письмо.
5. **evidence** (Haiku): из diff или файла достаём 1–3 факта вида `{file, line, quote, why_relevant}`.
6. **draft** (Sonnet): письмо и, если уместно, комментарий. Используем только evidence и `facts.yaml`. Каждое утверждение в тексте размечается ссылкой на evidence или факт.

### Инкрементальность, дедупликация, suppression

- `runs(source, last_run_at)`. Запросы к GitHub идут с `updated:>=last_run_at`.
- Upsert сигналов по `(repo, kind, number_or_path)`. Если `updated_at` не изменился, LLM не вызываем.
- Человек определяется по `github_login`, email приводим к нижнему регистру. Если у человека несколько сигналов, черновик пишем по лучшему.
- Правило: одно касание на человека за 90 дней во всех каналах.
- Suppression проверяем дважды: до вызова Sonnet и перед отправкой.

## Drex: выбор продукта

Запрос `POST https://console.nace.ai/v1/systemone` (поля по console.nace.ai/docs: choice → `criteria`, noul → `instructions`):

```json
{
  "model": "drex-latest",
  "state": "<repo description + сработавшие сигналы + фрагменты кода>",
  "questions": {
    "product": {"type": "choice", "criteria": {
      "drex": "LLM used to pick among fixed labels/options (classification, judge, guardrail, tool choice)",
      "router": "Requests routed between models, hard-coded model, fallback/retry logic",
      "browser": "Agent controls a browser or screen and picks next action",
      "docs": "Parsing/OCR/extraction of PDFs, invoices, forms",
      "search": "RAG retrieval / reranking over files",
      "finance": "Fraud, credit, AML, reconciliation decisions",
      "none": "No real decision problem here"
    }},
    "worth_contacting": {"type": "noul", "instructions": "Is this an active, real project (not a tutorial or toy) where switching would matter?"}
  }
}
```

`drex_fit = P(product) × P(worth_contacting)`. Если победил `none` или `drex_fit < 0.35`, лид остаётся в Leads со статусом `skipped`, черновик не пишем. Так ClickHouse честно показывает слабый fit.

Fallback-аргумент для черновиков: «не выкидывай свою LLM: Drex идёт первым, при `confidence < 0.8` запрос уходит в твою текущую модель».

## signals.yaml

```yaml
router:
  strong:  [litellm, routellm, notdiamond, semantic-router, portkey-ai]
  medium:  ['Router(', 'fallbacks=', 'except RateLimitError', 'model="gpt-', 'model="claude-']
  weak:    ['rate limit', 'too expensive', 'latency', 'provider outage']
  stargazers_of: [lm-sys/RouteLLM, aurelio-labs/semantic-router]
```

Полный каталог (заполняется по этой таблице):

| Продукт | S: зависимости | M: шаблоны в коде | W: текст |
|---|---|---|---|
| drex: классификация | instructor, outlines, guidance, marvin, dspy, setfit, transformers | `Literal[`, `generate.choice`, `select(`, `logprobs=True`, `logit_bias`, "respond with only", "classify the following", "answer yes or no", zero-shot-classification | inconsistent labels, failed to parse JSON |
| drex: замена Jev | @typesafe-ai/sdk | TYPESAFE_BASE_URL, TYPESAFE_API_KEY | Jev, TypeSafe |
| drex: judge/evals | deepeval, ragas, promptfoo, trulens | "rate on a scale of", llm-rubric, "which response is better" | judge is expensive |
| drex: guardrails | guardrails-ai, nemoguardrails, llm-guard | llama-guard, moderations.create | jailbreak, moderation latency |
| drex: выбор инструмента | langgraph, crewai, autogen, smolagents | `bind_tools(`, `tool_choice=`, `if intent ==` | agent picks wrong tool |
| router | litellm, routellm, notdiamond, semantic-router, portkey-ai | Router(, fallbacks=, жёстко прописанная модель, tenacity вокруг LLM | rate limit, too expensive, outage |
| browser | browser-use, @browserbasehq/stagehand, skyvern, agentql, browserbase, @playwright/mcp | computer_20, pyautogui + LLM, screenshot → LLM | clicks wrong element, too slow per step |
| docs | llama-parse, unstructured, docling, marker-pdf, pymupdf4llm, azure-ai-documentintelligence, azure-ai-formrecognizer, amazon-textract, google-cloud-documentai, pytesseract | "extract the following fields", invoice/receipt/KYC | tables broken, OCR errors |
| search | llama-index, langchain, chromadb, faiss-cpu, cohere, FlagEmbedding, rerankers, ragatouille | VectorStoreIndex.from_documents, CrossEncoder(, RetrievalQA | bad retrieval, irrelevant chunks |
| finance | plaid, sec-edgar-downloader, finbert, quickbooks/xero SDK | fraud, aml, kyc, credit_score, reconciliation | false positives in fraud |
| drex 2.0 (открытые веса) | ollama, llama-cpp-python, vllm | Modelfile, .gguf | on-prem, air-gapped |
| MCP | — | .mcp.json, AGENTS.md, CLAUDE.md, .cursor/rules | — |

Код обрабатывает файл один раз, отдельной логики под каждый продукт нет.

## facts.yaml (единственный источник цифр о Nace)

- Drex Max v1.2: медианная задержка ~171 мс, $0.03–0.04 за 1M входных токенов, выход не тарифицируется.
- $5 бесплатно при регистрации, далее $5 в месяц.
- Artificial Analysis Decision Index: #3 из 18 (Drex Max v1.1). **«#1» не пишем.**
- Совместим с Jev по протоколу: достаточно `TYPESAFE_BASE_URL=https://console.nace.ai`.
- Drex Router: 57–87 мс на ход. Drex 2.0: открытые веса, Ollama/llama.cpp.
- SDK: `pip install nace-sdk`, `npm install nace-sdk`. MCP: `claude mcp add nace -- uvx nace-mcp`.

## Правила для черновиков

- Письмо до 120 слов, обычный текст.
- Ровно одна ссылка на код (файл или строка), одна ссылка `/r/<id>`, один призыв к действию.
- Без слов «revolutionary» и «I love your work», без цифр не из `facts.yaml`.
- Комментарий в GitHub без продажной ссылки: техническая суть и одно упоминание Drex. Пишем только там, где комментарий по делу.
- В конце P.S.: «I'm working on a GTM project with Nace».
- Один продукт на сообщение. Остальные подходящие продукты сохраняем в лиде.

## Схема БД (Turso)

```sql
runs(source TEXT PRIMARY KEY, last_run_at TEXT)
repos(full_name TEXT PRIMARY KEY, stars INT, is_org INT, pushed_at TEXT, archived INT, fork INT)
people(login TEXT PRIMARY KEY, name TEXT, email TEXT, company TEXT, blog TEXT, followers INT)
signals(id INTEGER PRIMARY KEY, repo TEXT, login TEXT, product TEXT, strength TEXT,
        kind TEXT, ref TEXT, url TEXT, updated_at TEXT, UNIQUE(repo, kind, ref))
leads(id INTEGER PRIMARY KEY, login TEXT UNIQUE, repo TEXT, product TEXT, alt_products TEXT,
      score REAL, drex_fit REAL, drex_raw TEXT, status TEXT,          -- new|skipped|drafted|approved|rejected|sent|replied
      human_label INT, reject_reason TEXT, contacted_at TEXT)
drafts(id INTEGER PRIMARY KEY, lead_id INT, channel TEXT, template_id INT, subject TEXT,
       body TEXT, evidence TEXT, edited INT, cost_usd REAL, latency_ms INT)
templates(id INTEGER PRIMARY KEY, product TEXT, channel TEXT, name TEXT, prompt TEXT, active INT)
events(id INTEGER PRIMARY KEY, lead_id INT, type TEXT, at TEXT, meta TEXT)  -- click|sent|reply|signup|adopted
suppression(value TEXT PRIMARY KEY, kind TEXT, reason TEXT)  -- email|login|domain
```

## Дашборд (4 экрана)

- **Inbox** (главный экран): split view, слева контекст (фрагмент diff, сигналы, разбор score, ответ Drex), справа черновик. Утверждения подсвечены и ведут на evidence. Клавиши `j/k` для навигации, `a` одобрить, `e` редактировать, `r` отклонить (причина выбирается одним кликом), `1/0` ручная метка «подходит / не подходит». В live кнопки «Open in Gmail» или «Open issue», затем «Mark sent».
- **Leads**: таблица с фильтрами по продукту, статусу, score и каналу. Outbox — это фильтр `status=approved|sent`.
- **Insights**: воронка, precision, стоимость и время лида, разбивка по продуктам и сигналам, история запусков cron.
- **Templates**: CRUD промптов для каждой пары продукт × канал, предпросмотр на реальном лиде.
- Плашка **DRY-RUN / LIVE** видна всегда.

## Метрики для защиты

| Метрика | Как считаем |
|---|---|
| Воронка | репо → сигналы → лиды → черновики → одобренные (→ отправленные → клики → ответы) |
| Precision скоринга | ~50 ручных меток в Inbox против решения Drex `worth_contacting` и выбора продукта |
| Качество черновиков | Слепая оценка 3–5 разработчиками по шкале 1–5: наши черновики против обычного шаблона |
| Стоимость и время лида | Сумма `cost_usd` и `latency_ms` по пайплайну против ~15 минут работы SDR вручную |
| Доля одобренных / правок | approved / drafted, доля `edited` |
| Live (если разрешат) | клики через `/r/<id>`, ответы, регистрации по реферальной ссылке (видит Nace) |

## Демо-набор

- LiteLLM: сильный fit (router).
- RAGFlow: средний (search, docs).
- ClickHouse: слабый, показываем, что инструмент отвечает `skipped`.
- Плюс 10–15 запросов по коду из `signals.yaml` с поиском по всему GitHub.

## Как масштабировать (раздел README, не строим)

- GH Archive / BigQuery вместо API: все публичные события PR раз в сутки.
- Каскад «ключевые слова → Drex → Sonnet» уже заложен. На масштабе добавляем batch API.
- Автоматическое одобрение при высоком score, человек выборочно проверяет ~10%.
- Отдельный домен для отправки, прогрев, лимиты в день.
- Тот же пайплайн подходит для Reddit и Discord, меняется только адаптер discover (см. ниже).

## Reddit и Discord (раздел README, не строим)

- **Reddit:** поиск по r/LocalLLaMA, r/LangChain, r/MachineLearning, r/LLMDevs. Сигналы — те же фразы из колонки W. Черновик — полезный ответ в треде от своего имени с раскрытием связи.
- **Discord:** каналы помощи в сообществах, где Nace уже присутствует, включая собственный Discord Nace. Только ручная отправка, селфботы запрещены ToS.

## План по дням

| День | Что делаем |
|---|---|
| 1 | Turso, `signals.yaml`, `facts.yaml`. Пайплайн: discover, filter, enrich, score (Drex). Первый прогон на трёх репо |
| 2 | evidence и draft. Next.js: Inbox и Leads, деплой на Vercel. **Включаем cron**, система начинает копить данные |
| 3 | Templates, Insights, `/r/[id]`. Размечаем ~50 лидов. Пилот, если разрешили. Пишем Part 2 |
| 4 | Система работает. Слепая оценка черновиков. Part 3, разделы README про Reddit, Discord и масштаб |
| 5 | Финальный снимок метрик, демо-видео, README, сдача |

## Что нужно от тебя

- [ ] Сообщение рекрутеру в Telegram (разрешение на пилот)
- [ ] Ключ Nace API (регистрация, $5 бесплатно) и реферальная ссылка
- [ ] Ключ OpenRouter
- [ ] Turso (через Vercel Marketplace или напрямую) и проект на Vercel
- [ ] Токен GitHub для Actions (`GH_TOKEN` с правами только на чтение публичных данных)
