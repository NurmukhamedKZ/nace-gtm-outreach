# Part 1: GitHub → Nace AI Outreach Engine (спека)

_Актуализировано 2026-12-08 по коду. Схемы — `docs/architecture.md`, запуск — `README.md`._

## Цель

Инструмент находит на GitHub разработчиков, у которых в коде **прямо сейчас** есть задача под один из продуктов Nace. Он выбирает, какой продукт им предложить, пишет персональное письмо или комментарий со ссылкой на конкретный код и ведёт всё через ревью в дашборде. Система работает сама 2–3 дня, и на защите показываем измеренные цифры, а не только демо.

Сюжет демо: «Ваш же Drex квалифицировал моих лидов: вот precision, цена одного лида и воронка».

## Принятые решения

| Тема | Решение |
|---|---|
| Режим | Сначала dry-run. Живой пилот на 20–30 писем, только если рекрутер разрешит |
| Отправка в live | Отправляет человек: кнопка «Open in Gmail» или «Open issue» с готовым текстом, затем «Mark sent». Автоматической отправки нет, о доставляемости не думаем |
| От чьего имени | От своего, тон разработчика, который пробовал Drex. Одна строка P.S. о проекте с Nace |
| Стек | Python-пайплайн → Turso (SQLite в облаке) ← Next.js на Vercel. Запуск раз в 3 ч локальным циклом `scripts/local-cron.sh`; workflow GitHub Actions готов, но задания не стартуют из-за блокировки аккаунта по биллингу |
| LLM | Через OpenRouter: Haiku извлекает доказательства из кода и пишет черновики (`DRAFT_MODELS`). Sonnet писал первую часть черновиков; заменён на Haiku из-за цены (~$0.016 против ~$0.001 за генерацию) |
| Drex (dogfooding) | Nace API `/v1/systemone`: выбор продукта и fit score для лида |
| Каналы MVP | Email и комментарий в GitHub issue/discussion. X/Twitter отложены |
| Контакты | Только публичное из GitHub: email из профиля, блог, email автора коммита (только для лидов, прошедших скоринг) |
| Атрибуция | `/r/<id>` → реферальная ссылка Nace. Ответы помечаем вручную. Детектор «Drex появился в коде» |
| Дедлайн | 3 дня (сокращён с 5) |

## Архитектура

```
scripts/local-cron.sh (раз в 3 ч)
  └─ pipeline/run.py
       discover → filter → enrich → score(Drex) → evidence(Haiku) → draft(Haiku)
                                   │
                                Turso (libSQL)
                                   │
Vercel: web/ (Next.js App Router)
  /  (Inbox)  /repos  /leads  /insights  /templates   /r/<token> (лог клика + редирект)
```

Структура репозитория:

```
pipeline/        Python: run.py, discover.py, rules.py, github.py, drex.py, llm.py, db.py, metrics.py, export_blind.py
pipeline/signals.yaml
pipeline/facts.yaml       fact sheet о Nace (единственный источник цифр для черновиков)
db/schema.sql             общая схема пайплайна и дашборда
web/             Next.js
scripts/local-cron.sh
.github/workflows/pipeline.yml
```

## Пайплайн

1. **discover**
   - Стартовые репо (`litellm`, `ragflow`, `clickhouse`): открытые PR и issues за последние 60 дней (авторы PR и issues).
   - Запросы из `signals.yaml` через GitHub code search, по ротации (в локальном цикле 40 запросов за прогон). Отдельного issue search нет.
   - Stargazers соседних репо (RouteLLM, semantic-router, browser-use, llama-parse, docling): последние 100 на каждое.
2. **filter**
   - Убираем форки, архивные репо и репо без пушей больше 60 дней.
   - Срабатывание отрицательных сигналов: `tutorial|course|homework|awesome-|example|demo`, репо Nace и конкурентов, сами пакеты-источники. Файлы из `reports/`, `benchmarks/`, `fixtures/`, `testdata/`, `vendor/`, `node_modules/` и тесты сигналов не дают.
   - На трёх стартовых репо пропускаются мейнтейнеры и сотрудники вендора (`vendor_staff`).
   - Убираем ботов (`[bot]`, dependabot), всё из suppression и всех, с кем был контакт за последние 90 дней.
   - Проектам, которые сами говорят, что работают без облака (`local_only`: темы репозитория и первые 2500 знаков README — local-first, fully local, offline), облачный API не предлагаем. Drex оценивает их как обычно; прошедшему отбор с продуктом `drex` пишем про открытые веса Drex 2.0 (`drex_open`), с любым другим продуктом — `skipped/local_only`. В группу integration такие не попадают. Не действует для репозитория, выбранного командой. Качество признака не измерено
3. **enrich**: профиль (`company`, `email`, `blog`, followers). Компанию восстанавливаем так: `company`, затем домен из корпоративного email, затем публичные организации. Email коммита достаём через `.patch` и только для лидов, прошедших скоринг. Адреса `@users.noreply.github.com` отбрасываем.
4. **score**: `score = signal_sum × drex_fit × freshness × reach`
   - `signal_sum`: S=1.0, M=0.6, W=0.3, суммируются по всем сигналам лида.
   - `drex_fit`, `product`: ответ Drex (см. ниже).
   - `freshness`: 1.0 при активности не старше 7 дней, затем линейно до 0.3 к 60 дням.
   - `reach`: log от звёзд и подписчиков. Репо организации даёт бонус. Канал зависит от охвата: популярным репо пишем в issue/discussion, у личных только письмо.
5. **evidence** (Haiku): из diff или файла достаём 1–3 факта вида `{file, line, quote, why_relevant}`.
6. **draft** (Haiku): письмо и, если уместно, комментарий. Используем только evidence и `facts.yaml`. Каждое утверждение в тексте размечается ссылкой на evidence или факт.

### Инкрементальность, дедупликация, suppression

- `cursors(source, last_run_at)`. Запросы к GitHub идут с `updated:>=last_run_at`.
- Upsert сигналов по `(repo, kind, number_or_path)`. Если `updated_at` не изменился, LLM не вызываем.
- Человек определяется по `github_login`, email приводим к нижнему регистру. Если у человека несколько сигналов, черновик пишем по лучшему.
- Правило: одно касание на человека за 90 дней во всех каналах.
- Suppression проверяем дважды: до генерации черновика и перед отправкой.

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

`drex_fit = P(product) × P(worth_contacting) × P(uses_not_provides)` (для всех лидов, включая авторов issue/discussion и участников заданного репозитория; признаки `drex_raw.issue_author` и `drex_raw.requested` остаются для дашборда и группы интеграций): третий вопрос — это приложение, которое пользуется инструментом, а не сам инструмент или витрина примеров. Если победил `none` или `drex_fit < 0.09` (порог в `web/fit.json`), лид остаётся в Leads со статусом `skipped`, черновик не пишем. Так ClickHouse честно показывает слабый fit.

Fallback-аргумент для черновиков: «не выкидывай свою LLM: Drex идёт первым, при `confidence < 0.8` запрос уходит в твою текущую модель».

### Группа integration: инструмент с подключаемыми движками

Проект, который сам является инструментом, клиентом не считается, но часть таких проектов даёт выбирать движки (загрузчики документов в open-webui, подключаемая LLM, сравнение PDF-конвертеров). Им предлагаем не «попробуйте», а добавить Nace ещё одним вариантом. Для этого кандидату (инструмент с достаточным `P(product) × P(worth_contacting)`) Drex отдельным вторым вызовом задаёт вопрос `accepts_engines`: в одном вызове с тремя основными он сдвигал их ответы. Лид попадает в группу, если он прошёл обычные отсевы, репозиторий не запрошен командой, `product != none`, `uses_not_provides < 0.5`, `accepts_engines >= 0.5` и `P(product) × P(worth_contacting) >= 0.35` (даже когда клиентский порог тоже пройден).

Черновик — новый issue в этом репозитории (`channel='github'`, `…/issues/new`): до 120 слов, без ссылок и упоминаний людей, с файлом или зависимостью из самого репозитория (не из открытых PR и не из текста issue), где подключаются движки, с вопросом, примут ли PR, и с P.S. о GTM-проекте с Nace. Промпт зашит в `pipeline/run.py`. Владельцам из `exclude_owners` и suppression предложения не пишем. На один репозиторий — одно предложение, остальные лиды получают `skipped: duplicate_repo`. В базе это `drex_raw.group = "integration"` и обычный статус `drafted`; в воронку и precision-метрики черновиков эти предложения не входят. Уже оценённых лидов переносит `run.py --integrations`. Качество группы не измерено.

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
- Ровно одна ссылка на код (файл или строка) и не больше одной ссылки `/r/<token>`.
- Пишущая модель получает описание репо и начало README, чтобы решить, что предлагать; пересказывать проект его автору нельзя. Приложению предлагаем попробовать продукт; проекту, чей продукт и есть эта работа, — принять pull request с Nace ещё одним движком (без строки про кредиты и без ссылки).
- Без продажного призыва: вместо «Reply / try it» строка «By the way, they are giving $5 free credits, so you can try it yourself: <ссылка>».
- Без слов «revolutionary» и «I love your work», без цифр не из `facts.yaml`.
- Комментарий в GitHub без продажной ссылки: техническая суть и одно упоминание Drex. Пишем только там, где комментарий по делу.
- Письмо заканчивается строкой «If you'd rather not hear from me, just say so.» и «P.S. Not from Nace — just doing a test project for a role there.»
- Любой черновик для GitHub заканчивается тем же раскрытием связи; если модель пропустила, пайплайн дописывает.
- Цифры Nace не подаются как собственный замер отправителя; внутренние номера доказательств (e1, e2) в текст не попадают.
- Одна строка кода — одно письмо: строки, которые уже цитирует черновик другого лида, из evidence убираются, не осталось ничего — `skipped: duplicate_evidence`.
- Один продукт на сообщение. Остальные подходящие продукты сохраняем в лиде.

## Схема БД (Turso)

Источник правды — `db/schema.sql`: `cursors`, `pipeline_runs`, `repos`, `people`, `signals`, `leads`, `drafts`, `templates`, `events`, `suppression`, `repo_requests`, `settings`.

## Дашборд (5 экранов)

Светлый минималистичный интерфейс в стиле nace.ai; на экране только то, что нужно для действия, остальное раскрывается.

- **Inbox:** слева очередь (в Drafted сначала клиенты, ниже блок «Integration»; второй строкой — откуда лид, его роль в репо и описание репо, то же в шапке карточки), справа одна карточка: «почему этот лид», черновик с подсветкой утверждений (источник по наведению), кнопки Approve / Edit / Reject и Fit / No fit; сигналы, score и ответ Drex — в «Details». Клавиши `j/k`, `a`, `e`, `r`, `1/0`. В live — «Open in Gmail» / «Open thread», затем «Mark sent».
- **Repos:** ввод любого публичного репозитория, статус анализа и ссылка на его лидов (PR, issues, участники за полгода с контактами).
- **Leads:** пять колонок и причина пропуска, остальное по клику на строку. Фильтры по продукту, статусу, каналу.
- **Insights:** черновики, стоимость черновика, precision, approval rate и воронка; остальное в «Details».
- **Templates:** CRUD промптов, предпросмотр по кнопке.
- Плашка **DRY-RUN / LIVE** видна всегда.

Роль: `owner`, если login совпадает с владельцем репо; иначе по списку контрибьюторов (места 1–3 — `top contributor`, дальше `contributor · N commits`), хранится в `drex_raw.role`; для уже стоящих в очереди дописывает `run.py --roles`. Слово «maintainer» не используем: GitHub этого не сообщает.

## Метрики для защиты

| Метрика | Как считаем |
|---|---|
| Воронка | репо → сигналы → лиды → черновики → одобренные (→ отправленные → клики → ответы) |
| Precision скоринга | ручные метки в Inbox против решения «fit»: продукт не `none` и `drex_fit` не ниже порога из `web/fit.json` |
| Качество черновиков | Слепая оценка 3–5 разработчиками по шкале 1–5: черновики Sonnet и Haiku против обычного шаблона |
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
- Каскад «ключевые слова → Drex → Haiku» уже заложен. На масштабе добавляем batch API.
- Автоматическое одобрение при высоком score, человек выборочно проверяет ~10%.
- Отдельный домен для отправки, прогрев, лимиты в день.
- Тот же пайплайн подходит для Reddit и Discord, меняется только адаптер discover (см. ниже).

## Reddit и Discord (раздел README, не строим)

- **Reddit:** поиск по r/LocalLLaMA, r/LangChain, r/MachineLearning, r/LLMDevs. Сигналы — те же фразы из колонки W. Черновик — полезный ответ в треде от своего имени с раскрытием связи.
- **Discord:** каналы помощи в сообществах, где Nace уже присутствует, включая собственный Discord Nace. Только ручная отправка, селфботы запрещены ToS.

## Что отличается от первоначального плана

- Cron в GitHub Actions заменён локальным циклом (блокировка аккаунта).
- Черновики пишет Haiku, а не Sonnet.
- Источник «stargazers» настроен, но на 2026-12-08 не дал ни одного сигнала.
- Дедлайн 3 дня вместо 5, без демо-видео: показ на защите вживую.
