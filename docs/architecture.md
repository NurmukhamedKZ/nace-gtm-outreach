# Архитектура Part 1: GitHub → Nace outreach engine

Пайплайн только читает GitHub и пишет черновики в базу. Модели вызываются по каскаду от дешёвой к дорогой, и до текстовых моделей доходят только лиды, которых пропустил Drex. Человек остаётся на каждом выходе наружу: дашборд ничего не отправляет сам, а клик по ссылке `/r/<token>` замыкает атрибуцию.

## 1. Компоненты

```mermaid
flowchart LR
    subgraph GH["GitHub (только чтение)"]
        SRC[("Публичные репо:<br/>PR, issues, код,<br/>зависимости, stargazers")]
    end

    CRON["scripts/local-cron.sh<br/>раз в 3 ч: полный прогон<br/>раз в 30 с: очередь репо"]

    subgraph PIPE["pipeline/ (Python)"]
        CFG["signals.yaml — что искать<br/>facts.yaml — единственный<br/>источник цифр о Nace"]
        RUN["run.py<br/>discover → filter → enrich<br/>→ score → evidence → draft"]
    end

    subgraph AI["Модели"]
        DREX["Nace Drex API<br/>/v1/systemone<br/>выбор продукта + fit"]
        HAIKU["OpenRouter · Haiku<br/>доказательства из кода<br/>и текст письма"]
    end

    DB[("Turso (SQLite в облаке)<br/>repos · people · signals · leads<br/>drafts · templates · events<br/>suppression · settings · repo_requests")]

    subgraph WEB["web/ (Next.js на Vercel, пароль)"]
        INBOX["Inbox — ревью черновиков"]
        REPOS["Repos — «Analyze repo»:<br/>любой публичный репозиторий"]
        LEADS["Leads — все лиды, Outbox"]
        INS["Insights — воронка,<br/>precision, цена лида"]
        TPL["Templates — промпты"]
        R["/r/[token] — без пароля"]
    end

    CRON --> RUN
    CFG --> RUN
    RUN -->|"GET / GraphQL query"| SRC
    RUN --> DREX & HAIKU
    RUN <-->|"пишет лидов и черновики,<br/>читает шаблоны и suppression"| DB
    INBOX & LEADS & INS & TPL <--> DB
    REPOS -->|"repo_requests: queued"| DB
    TEAM --> REPOS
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
    Note over P: filter: форки, архив, >60 дн,<br/>туториалы, боты, сотрудники вендора,<br/>suppression, контакт <90 дн
    P->>G: профиль: имя, компания, email
    P->>D: state = репо + сигналы + код<br/>Q1 choice: какой продукт Nace?<br/>Q2 noul: стоит ли писать?
    D-->>P: probabilities (~180 мс)
    Note over P: score = сила сигналов × drex_fit<br/>× свежесть × охват<br/>none или fit < 0.35 → skipped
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

## 3. «Analyze repo»: любой публичный репозиторий

```mermaid
sequenceDiagram
    autonumber
    participant U as Growth-команда (Repos)
    participant DB as Turso
    participant W as local-cron.sh → run.py --queue
    participant G as GitHub API (core, без code search)

    U->>DB: owner/name → repo_requests: queued
    W->>DB: каждые 30 с: взять queued → running
    W->>G: репо (только публичный), 30 PR + 30 issues
    W->>G: топ-30 контрибьюторов: профиль, публичный контакт
    W->>G: дерево репо: зависимости и код → строка-доказательство
    Note over W: в репо сигналов нет → 3 свежих репо самого<br/>контрибьютора; нет и там → skipped
    Note over W: дальше тот же путь: Drex → evidence → draft,<br/>до 10 черновиков
    W->>DB: done / failed + счётчики
    U->>DB: /leads?repo=owner/name (страница обновляется раз в 5 с)
```

Полный прогон идёт в фоне и длится около часа, очередь работает параллельно с ним. Чтобы два процесса не написали одному человеку, лид берётся одним атомарным `UPDATE … WHERE status='new'`.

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
| Дашборд | `web/app/` (Inbox `/`, `/repos`, `/leads`, `/insights`, `/templates`, `/r/[token]`) |
| Воркер (очередь и cron) | `scripts/local-cron.sh` (`.github/workflows/pipeline.yml` сейчас не используется) |
