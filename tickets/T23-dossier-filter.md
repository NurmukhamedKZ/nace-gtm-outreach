# T23 — вывод досье как фильтр перед очередью; строка Jev как доказательство

Main: сессия `Lead evaluation dataset and system improvement plan`. Модель кодера Sonnet, effort high. Срок: замеры до 15:30 10.12. Параллельно T24 правит `rules.alive` и `run.commit_email` — их не трогай.

Зачем. На стенде (`runs/main-1300`) в очередь попадают 30 негодных из 50, в основном сами инструменты, библиотеки и код к статьям (unstract, MIRIX, chunky, filewizard, opencapture, candlekeep, markitdown-gui, simple-jev, FORGE, Memslides, molmoweb). Досье (`pipeline/dossier.py`, Haiku) для лидов, прошедших отбор, уже строится и даёт вывод `kind.is` ∈ application / library / tool / example / paper с проверенной цитатой. Во входе Drex досье вредило (T17), а как отдельный фильтр не пробовалось.

## Читать
- `CLAUDE.md`, `docs/eval.md` (T16, T17, T21), `tickets/T17-dossier.md`.
- Код: `pipeline/dossier.py` (`KINDS`, `build`), `run.dossier_of`, `run.dossier_evidence`, `run.quoted_lines`, `run.process_lead` (порядок шагов после `judge`), `eval/bench.py` (путь до очереди).

## Решения (приняты с пользователем)
Каждое — отдельный коммит, мерится отдельно:
1. **D — фильтр по выводу досье.** После отбора, до черновика: если досье есть и его `kind.is` ∈ {library, tool, example, paper} — лид `skipped` с `skip_reason: dossier_<kind>`, черновик не пишется. Нет досье или `kind` пустой — как сейчас. Цитата вывода — в `drex_raw` (дашборд покажет причину). Отбор (`judge`) не меняется. Группа integration не затрагивается.
2. **C — строка Jev как доказательство.** Если у лида сигнал из пакетов/строк Jev (`signals.yaml` → `search_first`) и ничего другого доказательством не нашлось — сама найденная строка (например, `"@typesafe-ai/sdk": "^0.7.0"` в `package.json`) годится доказательством: человек уже платит конкуренту с совместимым API. Только для Jev, не для остальных пакетов.

## Замер
- Стенд против `runs/main-1300`, шум отбора `base-pinned-1 base-pinned-2`. Для D шум очереди — пара: прогон на имеющемся кэше досье и прогон с `--fresh-models` (Haiku, ~$0.15). Правило — как в `main` (ветви а/б).
- Бюджет OpenRouter на T23 — до $0.3, сообщай траты.

## Не менять
`judge`, `drex.py`, пороги, `db/`, `facts.yaml`, `rules.alive`, `commit_email`. Боевая база — только копия. Не пушить.

## Проверки
pytest: D (каждый `kind`, нет досье, пустой `kind`); C (Jev-строка без другого доказательства → доказательство; не-Jev пакет → как сейчас).

## Готово, когда
pytest зелёный. Сообщение main: по каждому коммиту — вердикт (ветвь), исправилось/испортилось поимённо, шум, траты; для D — какие годные он отрезал и что сказало досье.
