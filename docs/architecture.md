# Архитектура Part 1: GitHub → Nace outreach engine

Пайплайн только читает GitHub и пишет черновики в базу. Модели вызываются каскадом, и до генерации доходят только лиды, которых пропустил Drex. Человек остаётся на каждом выходе наружу: дашборд ничего не отправляет сам, а клик по ссылке `/r/<token>` замыкает атрибуцию.

## 1. Компоненты

```mermaid
flowchart LR
    subgraph GH["GitHub (только чтение)"]
        SRC[("Публичные репо:<br/>PR, issues, код,<br/>зависимости, stargazers")]
    end

    subgraph PIPE["pipeline/ (Python), на локальной машине"]
        CRON["scripts/local-cron.sh<br/>каждые 3 ч"]
        CFG["signals.yaml — что искать<br/>facts.yaml — единственный<br/>источник цифр о Nace"]
        RUN["run.py<br/>discover → filter → enrich<br/>→ score → evidence → draft"]
    end

    subgraph AI["Модели"]
        DREX["Nace Drex API<br/>/v1/systemone<br/>выбор продукта + fit"]
        HAIKU["OpenRouter · Haiku<br/>доказательства из кода"]
        WRITER["OpenRouter · Haiku<br/>текст письма (DRAFT_MODELS)"]
    end

    DB[("Turso (SQLite в облаке)<br/>repos · people · signals · leads<br/>drafts · templates · events<br/>suppression · settings")]

    subgraph WEB["web/ (Next.js на Vercel, пароль)"]
        INBOX["Inbox — ревью черновиков"]
        LEADS["Leads — все лиды, Outbox"]
        INS["Insights — воронка,<br/>precision, цена лида"]
        TPL["Templates — промпты"]
        REPOS["Repos — Analyze repo"]
        R["/r/[token] — без пароля"]
    end

    CRON --> RUN
    CFG --> RUN
    RUN -->|"GET / GraphQL query"| SRC
    RUN --> DREX & HAIKU & WRITER
    RUN <-->|"пишет лидов и черновики,<br/>читает шаблоны и suppression"| DB
    INBOX & LEADS & INS & TPL & REPOS <--> DB
    DB -.->|"очередь repo_requests,<br/>опрос каждые 30 с"| CRON
    TEAM(["Growth-команда"]) --> INBOX
    INBOX -->|"LIVE: открыть Gmail / issue<br/>с готовым текстом"| TEAM
    TEAM -->|"отправляет вручную"| DEV(["Разработчик-лид"])
    DEV -->|"клик по ссылке"| R
    R -->|"событие click"| DB
    R -->|"302"| NACE["console.nace.ai/invite<br/>(реферальная ссылка, $5)"]
```

## 2. Путь одного лида: от кода на GitHub до клика

```mermaid
sequenceDiagram
    autonumber
    participant C as local-cron.sh
    participant P as run.py
    participant G as GitHub API
    participant D as Drex
    participant H as Haiku
    participant DB as Turso
    participant U as Growth-команда (Inbox)
    participant L as Лид

    C->>P: запуск каждые 3 ч
    P->>DB: курсоры: что уже обработано
    P->>G: поиск по коду (litellm в requirements,<br/>"respond with only", TYPESAFE_BASE_URL…)<br/>+ свежие PR/issues seed-репо + stargazers
    G-->>P: файлы, строки, авторы
    P->>DB: upsert сигналов (S/M/W), без дублей
    Note over P: filter: форки, архив, >60 дн,<br/>туториалы, боты, сотрудники вендора, проекты «без облака»,<br/>suppression, контакт <90 дн
    P->>G: профиль: имя, компания, email
    P->>D: state = репо + сигналы + код<br/>Q1 choice: какой продукт Nace?<br/>Q2 noul: стоит ли писать?
    D-->>P: probabilities (~180 мс)
    Note over P: score = сила сигналов × drex_fit<br/>× свежесть × охват<br/>none или fit < 0.09 → skipped
    P->>H: сниппеты + файл/дифф
    H-->>P: 1–3 evidence {file, line, quote, url}
    P->>DB: активный шаблон (продукт × канал)
    P->>H: шаблон + EVIDENCE + FACTS + ссылка /r/token
    H-->>P: {subject, body, claims}
    Note over P: проверка: claim = подстрока body,<br/>цифры только из FACTS/EVIDENCE,<br/>иначе 1 перегенерация
    P->>DB: lead = drafted, cost, latency
    U->>DB: Inbox: j/k, a (approve), r (reject + причина),<br/>1/0 (метка для precision)
    Note over U: DRY-RUN: «Mark sent (dry-run)»<br/>LIVE: открыть Gmail → отправить руками
    U-->>L: письмо со ссылкой на его строку кода
    L->>DB: клик /r/token → событие click
    DB-->>L: 302 на реферальную ссылку Nace
```

## Ветка integration

Инструментам-кандидатам Drex вторым вызовом задаёт `accepts_engines` (`drex.ask_engines`), основной запрос из трёх вопросов не меняется. Дальше лид уходит по одной из двух веток. Клиент: письмо или комментарий, как выше. Инструмент с подключаемыми движками (`drex.integration`: `uses_not_provides < 0.5` и `accepts_engines >= 0.5`): `run.propose` ищет строки, где подключаются движки, и пишет черновик нового issue в этот репозиторий, один на репозиторий. Email не нужен, ничего не создаётся на GitHub: в LIVE человек сам открывает `…/issues/new` и вставляет текст. `run.py --integrations` проходит по уже оценённым открытым лидам и переносит только подходящих.

## Анализ репозитория и переписывание писем

В режиме `--repo` человека судят по его собственным коммитам (до 5 последних, `run.py`): сигнал, доказательство и ссылка — только на добавленную им строку. Чужие строки репозитория ему не приписываются.

Для черновика доказательство сначала ищется там, где найденный пакет используется (`run.usage_sources`, tarball репозитория до 40 МБ), затем в прежних источниках. Файлы настроек (`settings.yml`, `tool.json`) пока не читаются. `run.py --redraft` переписывает письма в очереди без повторного отбора.

## Где что в коде

| Шаг | Файл |
|---|---|
| Оркестрация и CLI | `pipeline/run.py` |
| GitHub API, лимиты | `pipeline/github.py` |
| Drex | `pipeline/drex.py` |
| OpenRouter | `pipeline/llm.py` |
| Фильтры, скоринг, проверка claims | `pipeline/rules.py` |
| БД (SQLite / Turso) | `pipeline/db.py`, схема `db/schema.sql` |
| Каталог сигналов | `pipeline/signals.yaml` |
| Цифры о Nace | `pipeline/facts.yaml` |
| Метрики и слепая оценка | `pipeline/metrics.py`, `pipeline/export_blind.py` |
| Дашборд | `web/app/` (Inbox `/`, `/leads`, `/insights`, `/templates`, `/r/[token]`) |
| Расписание | `scripts/local-cron.sh` (workflow `.github/workflows/pipeline.yml` ждёт разблокировки аккаунта) |

## Где промпты

| Шаг | Где | Модель |
|---|---|---|
| Выбор продукта и «стоит ли писать»; отдельным вызовом «подключаются ли движки» | `pipeline/drex.py` (`CHOICES`, `QUESTIONS`, `ENGINES`) | Drex |
| Тот же вопрос без ключа Nace | `pipeline/drex.py` | Haiku |
| Доказательства из кода | `pipeline/run.py`, `extract_evidence` | Haiku |
| Предложение интеграции (issue) | `pipeline/run.py`, `INTEGRATION_PROMPT` | Haiku |
| Шаблон письма и комментария | таблица `templates` (начальные тексты в `db/schema.sql`), правится в дашборде | Haiku |
| Обвязка шаблона: имя продукта, запрет выдумывать, формат claims | `pipeline/run.py`, `write_draft` | Haiku |
