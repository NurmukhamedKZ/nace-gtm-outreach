# Воркфлоу (облегчённый, локальный)

Main (сессия `nace-test-3f`) пишет тикеты и говорит с пользователем, кодеры пишут код. Без GitHub issues, PR и CI.

## Где что

- **Спека продукта:** `SPEC.md`
- **Тикеты:** `tickets/T<N>-<slug>.md` (спека тикета = этот файл + ссылки из него)
- **Контракт T1 ↔ T2:** `db/schema.sql`, `pipeline/facts.yaml`. Менять только через main.
- **Данные для разработки UI:** `db/seed.sql` (фейковые лиды)
- **Протокол кодера:** `docs/agents/coder.md`

## Ветки

- База: локальная `main`. Ветка тикета: `t<N>-<slug>`, worktree: `.claude/worktrees/t<N>-<slug>` от `main`.
- Кодер коммитит в свою ветку и не пушит. Вливает main: `git merge --no-ff t<N>-<slug>`, затем убирает worktree.
- `.env` (ключи) не в git: main копирует его в worktree при запуске.

## Кодер

- Модель `claude-sonnet-5-5`, effort `high`, `--permission-mode auto`, имя сессии `T<N>`.
- Запуск: `claude --model claude-sonnet-5-5 --effort high --permission-mode auto -n 'T<N>' 'Ты кодер тикета T<N>. Main: nace-test-3f. Прочитай docs/agents/coder.md и следуй ему.'`

## Автономность

`автономный`: main отвечает кодеру сам, если ответ следует из SPEC.md, тикета или решений пользователя; решения продукта спрашивает у пользователя. Ревью и проверки зелёные — main вливает ветку сам и сообщает пользователю.

## Параллельные кодеры

T1 трогает только `pipeline/` и `.github/` (T3), T2 только `web/`. `db/` и `pipeline/facts.yaml` не трогает никто, кроме main.
