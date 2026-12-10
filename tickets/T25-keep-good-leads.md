# T25 — не терять годных: Jev и «без облака», строка «боли» как доказательство, личный проект сотрудника

Main: сессия `Lead evaluation dataset and system improvement plan`. Модель кодера Sonnet, effort high. **Срок: замеры до 16:15 10.12**, позже — не вливаем. Ветка от `jev-pass` (коммит `ccf2dd9`: пользователь Jev проходит, что бы ни ответил Drex; `run.jev`, `run.jev_user`).

Зачем. На свежих 100 (10 декабря) среди отсеянных 26 годных: «без облака» 6 (5 из них вызывают облачный API Jev), «нет доказательства» 7 (4 — строки вида «Respond with EXACTLY one of…»), сотрудник вендора 2 (личные проекты сотрудников Microsoft/Databricks с Jev). Это подсмотрено на тех же лидах, на которых мерим, — в отчёте так и пиши.

## Читать
- `CLAUDE.md`, `docs/eval.md` (раздел «Свежие 100»), `private/PREREG.md` (последние разделы).
- Код: `run.judge` (ветка `local_only`), `rules.local_only`, `run.jev`, `run.jev_user`, `run.jev_evidence`, `run.extract_evidence`, `run.vendor_staff`, `run.disqualified`, `rules.tool_vendor`, `rules.works_for`, `signals.yaml` (`code_only`, `searched_with`, medium-шаблоны «боли» у drex).

## Решения (приняты с пользователем)
Каждое — отдельный коммит, мерится отдельно против прогона `jev-pass`:
1. **Пользователь Jev не «только локальный»**: если `jev_user(cfg, signals)`, пометку `local_only` не ставить (проект ходит в облачный API).
2. **Строка «боли» — доказательство**: как `jev_evidence`, но для сигналов, найденных шаблонами «боли» и structured output (`reply with only`, `respond with exactly one of`, `reply with exactly one of`, `.with_structured_output(`, `.withStructuredOutput(`, `await generateObject(`, `Output.choice(`): если другого доказательства нет — сама найденная строка, заново найденная в файле, с теми же защитами от ключей (`rules.redact`, `OPAQUE`, только `rules.own_work`). Обобщи `jev_evidence`, не копируй.
3. **Личный проект сотрудника — не «вендор»**: проверку сотрудника вендора (`vendor_staff` и где ещё она срабатывает до Drex) не применять, если репозиторий лида — его собственный (владелец = логин, не организация). Репозитории организаций — как сейчас.

## Замер
```
export EVAL_DIR=/Users/nurma/vscode_projects/nace-eval-300
L=/Users/nurma/vscode_projects/nace_test/labeling
.venv/bin/python eval/bench.py --code <папка> --name <прогон> \
  --labels $L/labels.csv $L/labels2.csv $L/labels3.csv $L/labels4.csv $L/labels-v2-A.csv $L/labels-v2-B.csv $L/labels-v2-C.csv $L/labels-v2-D.csv \
  --as-of $L/leads5.json=2026-12-10 --as-of $L/leads6.json=2026-12-10 \
  --baseline jev-pass --noise base300-1 base300-2
```
300 лидов (база — копия прогона свежих 100). Прогоны `base300-1/2` и `jev-pass` делает main, жди файлы в `$EVAL_DIR/runs/`. Бюджет OpenRouter — до $0.3.

## Не менять
`drex.py`, `dossier.py`, `eval/`, `db/`, `facts.yaml`, пороги. Боевая база — только копия. Не пушить.

## Проверки
pytest на каждый пункт (Jev + local_only; строка «боли» без другого доказательства и строка с ключом; личный репозиторий и репозиторий организации).

## Готово, когда
pytest зелёный. Сообщение main: по каждому коммиту — вердикт (ветвь), исправилось/испортилось поимённо (без весов и с весами), траты.
