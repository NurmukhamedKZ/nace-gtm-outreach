-- Общая схема для pipeline/ (Python, пишет) и web/ (Next.js, читает и меняет статусы).
-- Контракт между T1 и T2: менять только через main.
-- Все даты — ISO 8601 UTC строкой. JSON-поля — TEXT с JSON.

CREATE TABLE IF NOT EXISTS cursors (            -- инкрементальность: последний запуск по источнику
  source TEXT PRIMARY KEY,                      -- 'repo:BerriAI/litellm' | 'code:<query>' | 'stars:<repo>'
  last_run_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (      -- история запусков cron для Insights
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  stats TEXT,                                   -- JSON: {"repos":..,"signals":..,"leads":..,"skipped":..,"drafted":..}
  cost_usd REAL NOT NULL DEFAULT 0,
  error TEXT
);

CREATE TABLE IF NOT EXISTS repos (
  full_name TEXT PRIMARY KEY,
  description TEXT,
  stars INTEGER, is_org INTEGER, fork INTEGER, archived INTEGER,
  pushed_at TEXT
);

CREATE TABLE IF NOT EXISTS people (
  login TEXT PRIMARY KEY,
  name TEXT, email TEXT,
  email_source TEXT CHECK (email_source IN ('profile','commit')),
  company TEXT,                                 -- поле company, иначе домен корп. email, иначе публичная org
  blog TEXT, twitter TEXT,
  followers INTEGER,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,
  login TEXT,                                   -- автор PR/issue/коммита или владелец репо
  product TEXT NOT NULL,                        -- drex|router|browser|docs|search|finance|drex_open|mcp
  strength TEXT NOT NULL CHECK (strength IN ('S','M','W')),
  kind TEXT NOT NULL,                           -- dependency|code|issue|pr|stargazer
  ref TEXT NOT NULL,                            -- путь файла, номер PR/issue или паттерн
  url TEXT,                                     -- ссылка на строку/PR/issue
  snippet TEXT,                                 -- фрагмент кода или текста
  updated_at TEXT,
  UNIQUE (repo, kind, ref)
);

CREATE TABLE IF NOT EXISTS leads (              -- один лид = один человек
  id INTEGER PRIMARY KEY,
  token TEXT NOT NULL UNIQUE,                   -- для /r/<token>, случайный, не id
  login TEXT NOT NULL UNIQUE,
  repo TEXT NOT NULL,                           -- репо лучшего сигнала
  product TEXT,                                 -- выбор Drex
  alt_products TEXT,                            -- JSON-массив остальных подходящих
  channel TEXT CHECK (channel IN ('email','github')),
  score REAL,
  score_breakdown TEXT,                         -- JSON: {"signal_sum":..,"drex_fit":..,"freshness":..,"reach":..}
  drex_fit REAL,
  drex_raw TEXT,                                -- JSON: ответ Drex целиком (probabilities)
  status TEXT NOT NULL DEFAULT 'new'
    CHECK (status IN ('new','skipped','drafted','approved','rejected','sent','replied')),
  human_label INTEGER CHECK (human_label IN (0,1)),   -- ручная метка в Inbox: 1 подходит, 0 нет
  reject_reason TEXT
    CHECK (reject_reason IN ('wrong_product','not_relevant','bad_tone','factual_error','other')),
  cost_usd REAL NOT NULL DEFAULT 0,             -- весь пайплайн по лиду: Drex + Haiku + Sonnet
  latency_ms INTEGER NOT NULL DEFAULT 0,
  contacted_at TEXT,
  created_at TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY,
  lead_id INTEGER NOT NULL REFERENCES leads(id),
  channel TEXT NOT NULL CHECK (channel IN ('email','github')),
  template_id INTEGER REFERENCES templates(id),
  subject TEXT,                                 -- только email
  body TEXT NOT NULL,                           -- готовый текст, трекинг-ссылка уже вставлена
  target_url TEXT,                              -- github: issue/discussion для комментария
  evidence TEXT,                                -- JSON: [{"id":"e1","file":..,"line":..,"quote":..,"url":..,"why_relevant":..}]
  claims TEXT,                                  -- JSON: [{"quote":"<точная подстрока body>","source":"evidence:e1"|"fact:<key>"}]
  edited INTEGER NOT NULL DEFAULT 0,
  model TEXT,
  cost_usd REAL NOT NULL DEFAULT 0,
  latency_ms INTEGER,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS templates (          -- промпты для Sonnet; правятся в Templates
  id INTEGER PRIMARY KEY,
  product TEXT NOT NULL,                        -- конкретный продукт или '*' (по умолчанию)
  channel TEXT NOT NULL CHECK (channel IN ('email','github')),
  name TEXT NOT NULL,
  prompt TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  lead_id INTEGER NOT NULL REFERENCES leads(id),
  type TEXT NOT NULL
    CHECK (type IN ('approved','rejected','edited','sent','click','reply','signup','adopted')),
  at TEXT NOT NULL,
  meta TEXT
);

CREATE TABLE IF NOT EXISTS suppression (
  value TEXT PRIMARY KEY,                       -- lower-case
  kind TEXT NOT NULL CHECK (kind IN ('email','login','domain')),
  reason TEXT
);

CREATE TABLE IF NOT EXISTS repo_requests (      -- «Analyze repo» из дашборда; обрабатывает локальный воркер
  id INTEGER PRIMARY KEY,
  repo TEXT NOT NULL,                           -- owner/name
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','done','failed')),
  requested_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  stats TEXT,                                   -- JSON: {"contributors":..,"prs":..,"issues":..,"leads":..,"drafted":..}
  error TEXT
);

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
INSERT OR IGNORE INTO settings VALUES ('mode', 'dry-run');   -- dry-run | live

INSERT OR IGNORE INTO templates (id, product, channel, name, prompt) VALUES
(1, '*', 'email', 'Default email',
'Write a cold email from a developer who has used Nace Drex to another developer.
Rules: max 120 words, plain text. Open with the specific code from EVIDENCE. Explain in 1-2 sentences how {product} fits that exact code.
If they already call an LLM for this, suggest keeping it as a fallback: Drex runs first, falls back when confidence < 0.8.
Use numbers ONLY from FACTS. Exactly two links: one code link from EVIDENCE and the tracking link {link}. No sales call to action: do not write "Reply", "try it" or "worth a look?". Mention the credits casually, on their own line, exactly like this: "By the way, they are giving $5 free credits, so you can try it yourself: {link}"
No flattery, no "revolutionary", no "I love your work". End with these two lines: "If you''d rather not hear from me, just say so." and "P.S. Not from Nace — just doing a test project for a role there."'),
(2, '*', 'github', 'Default GitHub comment',
'Write a short technical GitHub comment (max 80 words) for the issue/discussion in EVIDENCE.
Address the technical problem first. Mention Drex once as one option, with one fact from FACTS. No links, no sales tone.
Only write it if the thread is actually about this problem.
End with: "P.S. Not from Nace — just doing a test project for a role there."');
