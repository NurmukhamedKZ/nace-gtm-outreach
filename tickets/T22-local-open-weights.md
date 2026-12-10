# T22 — локальным проектам с задачей выбора — открытые веса Drex 2.0

Main: сессия `Lead evaluation dataset and system improvement plan`. Модель кодера Sonnet, effort high. Срок: код и замер до 16:00 10.12 (в 17:00 заморозка). Параллельно T17 правит `run.process_lead` и доказательства — дифф в `run.py` держи минимальным.

Зачем. Фильтр `local_only` отсеивает до Drex проекты, которые сами пишут, что работают без облака. Среди 200 размеченных он срезает 8 годных (по задаче и человеку). Облачный API им не нужен, но у Nace есть открытые веса Drex 2.0 (`pipeline/facts.yaml`, `open_weights`). Drex 2.0 — решающая модель: только выбор из вариантов, не OCR и не поиск.

## Читать
- `CLAUDE.md`, `pipeline/facts.yaml` (`open_weights` исправлен 10.12 по карточке модели).
- Код: `run.judge` (ветка `rules.local_only`), `run.process_lead`, `run.PRODUCT_NAMES`, `run.write_draft`, `drex.fit`, `rules.local_only`, `web/lib/logic.ts` (`PRODUCTS`, там уже есть `drex_open`).

## Решения (приняты с пользователем)
1. Лида с `local_only` больше **не отсеивать до Drex** (кроме прежнего: запрошенный командой репозиторий фильтр и так не трогает). Drex оценивает его как обычно; в `drex_raw` пометка `local_only: true`.
2. Если лид прошёл отбор и продукт Drex — `drex` (выбор из вариантов), продукт лида становится `drex_open`, письмо предлагает открытые веса Drex 2.0. Любой другой продукт (docs, search, router, finance, browser) — `skipped`, `skip_reason: local_only`, как сейчас. Browser не включаем, пока Nace не подтвердит, что Drex 2.0 для этого годится.
3. `PRODUCT_NAMES["drex_open"] = "Drex 2.0 (open weights)"`. Письмо: только факты из `facts.yaml` (`open_weights`, `confidence`), без облачного API, цен, реферального кредита и обещаний «запустится у вас»; раскрытие связи с Nace — как во всех письмах. Ссылка `/r/<token>` — как у всех.
4. Группа integration и прочая логика не меняются.

## Не менять
`db/schema.sql`, `facts.yaml`, `eval/`, пороги. Боевая база — только копия. Не пушить.

## Проверки
- pytest: локальный лид с продуктом drex → `drex_open` и черновик без облачных обещаний (записанный ответ модели); локальный с docs → `skipped/local_only`; нелокальный — без изменений.
- Стенд против `runs/t21-gate-final` (шум `base-pinned-1 base-pinned-2`), правило как в main.

## Готово, когда
pytest зелёный. Сообщение main: вердикт стенда, исправилось/испортилось поимённо, сколько лидов в базе-копии стали бы `drex_open`, один пример черновика (в `private/t22-example.md`, не в git).
