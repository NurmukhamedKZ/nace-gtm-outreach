# Engineering-led growth

### 1. `r.nace.ai/<url>`: префикс-ридер для PDF без регистрации
- **Как работает:** Ставишь префикс перед любой ссылкой на PDF или скан, например `curl https://r.nace.ai/https://site.com/10-K.pdf`, и получаешь markdown со ссылками на страницы. Без ключа действует дневной лимит страниц на IP, с ключом лимит выше и открывается `ground`. В каждом ответе есть заголовок `X-Nace-Upgrade` со ссылкой на консоль.
- **Для кого:** Разработчики RAG и агентов, которые сейчас вставляют `r.jina.ai` в промпты, ноутбуки и пайплайны. Сюда же агенты (Claude Code, Cursor), которые сами получают документы по URL.
- **Почему даст рост:** Префикс-URL копируют в README, промпты и гайды, и он расходится сам. Именно так Jina Reader набрал 12.3k звёзд. Jina разбирает PDF через PDF.js, без OCR и таблиц, а у Nace Parse Index 0.834, поэтому на сканах разница видна с первого запроса. Каждый вызов знакомит человека с Perception, а на объёме ему уже нужен ключ.
- **ICE:** Impact 5/5 · Confidence 3/5 · Ease 4/5
- **Проверить:** У Jina Reader 12.3k звёзд, PDF он парсит через PDF.js, анонимные запросы ограничены сильнее всего (https://github.com/jina-ai/reader). Document endpoints Nace уже принимают публичный URL, а бесплатного эндпоинта без ключа у Nace нет (https://www.nace.ai/perception.md). Лидерборд Parse Index: https://www.nace.ai/perception.md.

### 2. `npx drex-replay`: «сколько сэкономил бы Router» на твоих собственных сессиях агента
- **Как работает:** CLI в стиле ccusage читает локальные логи `~/.claude/projects/*.jsonl`, `~/.codex/sessions` и `opencode.db`. Каждый ход он прогоняет через `/v1/route` (по $0.02/1M, это укладывается в бесплатные $5) и печатает таблицу: какие ходы ушли бы на Haiku или Flash, итоговые $ и % экономии. Отдельно генерирует SVG-бейдж для README.
- **Для кого:** Активные пользователи Claude Code, Codex и opencode, которые уже считают свои траты через ccusage (около 180k загрузок в неделю).
- **Почему даст рост:** Спрос на «посчитай мои токены» уже доказан: у ccusage 19.8k звёзд. При этом у Drex Router нет replay по своим логам, есть только бенчмарки вендора. Скриншот вида «−38% на моих сессиях» люди публикуют сами. Для replay нужен API-ключ, а следующий шаг после него — Router в своём агенте или в opencode/Kapitsa. Это отличается от «cost lint»: тот смотрит код в PR, а replay работает по реальным ходам агента.
- **ICE:** Impact 4/5 · Confidence 4/5 · Ease 4/5
- **Проверить:** ccusage: 19 775 звёзд и 179 525 загрузок npm за неделю 30.11–06.12.2026 (https://github.com/ryoppippi/ccusage, https://api.npmjs.org/downloads/point/last-week/ccusage). Форматы логов Codex и opencode: https://www.mintlify.com/ryoppippi/ccusage/family/codex. Страница Router не упоминает ни калькулятор, ни replay (https://www.nace.ai/drex/router). Shadow-оценки у LiteLLM живут только внутри прокси, для логов отдельного разработчика их нет (https://docs.litellm.ai/blog/auto-router-shadow-evaluations).

### 3. `playwright-pick`: self-healing локаторы, где модель выбирает элемент, а не пишет селектор
- **Как работает:** Когда локатор падает, плагин собирает до 512 кандидатов из accessibility tree и делает скриншот. Дальше он задаёт Drex вопрос `choice`: «какой из элементов — кнопка Checkout?». При p > 0.9 тест продолжается, а исправленный локатор попадает в отчёт как diff. При меньшей уверенности тест падает как обычно.
- **Для кого:** QA-инженеры и команды с нестабильными e2e на Playwright.
- **Почему даст рост:** Существующие хилеры (playwright-smart-locators, self-healer, playwright-selfheal-ai) просят LLM сгенерировать селектор. Это медленно и дорого, к тому же модель может выдумать селектор. Drex выбирает из реально существующих элементов за ~171 мс и отдаёт вероятность, то есть порог доверия встроен изначально. QA-инструмент попадает в CI компании, а дальше естественно продавать Drex for browser use.
- **ICE:** Impact 4/5 · Confidence 3/5 · Ease 4/5
- **Проверить:** У @playwright/test 147M загрузок npm за неделю (https://api.npmjs.org/downloads/point/last-week/@playwright/test). Конкуренты генерируют селекторы через LLM: https://pypi.org/project/playwright-smart-locators/, https://pypi.org/project/self-healer/0.1.1/. Своего хилера у Nace нет: в организации есть только drex-browser-harness (https://github.com/nace-ai). Лимит 512 вариантов и 8 картинок: https://www.nace.ai/drex.

### 4. Shadow → cascade в `nace-sdk`: доказать качество на своём проде, затем переключиться одной строкой
- **Как работает:** `nace.shadow(openai_client)` в фоне зеркалит в Drex вызовы-классификации (enum в structured output, короткие ответы из фиксированного списка). Через неделю SDK печатает отчёт: «совпадение 94%, p50 171 мс против 1.4 с, −$X в месяц». После этого `nace.cascade(client, min_p=0.9)` отвечает через Drex, когда тот уверен, а остальное отправляет в исходную LLM.
- **Для кого:** Бэкенд-команды, у которых в проде классификаторы на GPT или Claude: интенты саппорта, модерация, роутинг тикетов, триаж.
- **Почему даст рост:** Главный барьер переезда — страх за качество, и shadow снимает его на собственном трафике, ничего не меняя в поведении. Калиброванные вероятности делают каскад безопасным, потому что неуверенные ответы по-прежнему уходят в LLM. В итоге Drex становится первым шагом каждого такого вызова. От Decision Arena это отличается тем, что работает на реальном трафике, а не в демо.
- **ICE:** Impact 5/5 · Confidence 3/5 · Ease 3/5
- **Проверить:** В документации SDK есть только «typed answers, retries and errors», а порогов, cascade и shadow нет (https://console.nace.ai/docs). Спрос на «typed functions» поверх LLM показывает Marvin с 6 215 звёздами (https://github.com/PrefectHQ/marvin). У nace-sdk сейчас 264 загрузки npm и 266 загрузок PyPI в неделю, так что расти есть куда (https://api.npmjs.org/downloads/point/last-week/nace-sdk, https://pypistats.org/packages/nace-sdk).

### 5. `drex-reward`: детектор успеха и функция награды для обучения роботов
- **Как работает:** Пакет оборачивает Drex (вопрос `noul` плюс до 8 кадров) в Gymnasium-wrapper и в reward-классификатор, совместимый с LeRobot. Вопрос «чашка лежит в ящике?» даёт p = 0.93, и это число идёт в RL как плотная награда. Открытые веса Drex 2.0 закрывают офлайн-разметку датасетов на своём GPU. Вместе с пакетом выходит прогон на RoboRewardBench.
- **Для кого:** Сообщество LeRobot (29.3k звёзд, хакатон в 100+ городах) и исследователи VLM-reward и HIL-SERL.
- **Почему даст рост:** Для награды нужна вероятность, а не текст, который потом приходится парсить. TOPReward показал, что вероятности токенов работают как zero-shot награда, а у Drex это нативный выход. 171 мс позволяют считать награду на каждом шаге в реальном времени. Ниша почти пустая, так что статьи начнут цитировать Drex, а датасеты на HF будут размечать им. Это совсем новая аудитория для Nace.
- **ICE:** Impact 3/5 · Confidence 3/5 · Ease 3/5
- **Проверить:** В LeRobot 29.3k звёзд и есть раздел Reward Models (SARM, TOPReward, Robometer) (https://github.com/huggingface/lerobot). TOPReward: https://arxiv.org/html/2602.19313. RoboReward и RoboRewardBench: https://arxiv.org/pdf/2601.00675v1. Масштаб хакатона: https://huggingface.co/LeRobot-worldwide-hackathon. На Drexathon был только «simulated robotics match», reward-моделей не делали (https://www.nace.ai/blog/drexathon-2026-recap).

### 6. «UglyDocs»: открытый вертикальный бенчмарк парсинга, которым не владеет LlamaIndex
- **Как работает:** На HF выкладывается датасет реальных «грязных» отраслевых документов с разметкой полей: AIA G702/G703, коносаменты, факсы с направлениями, налоговые формы, ипотечные пакеты. К нему прилагается харнесс, который прогоняет любой парсер, и публичный лидерборд, куда вендоры сдают свои результаты PR'ом.
- **Для кого:** IDP-инженеры в страховании, ипотеке, логистике и строительстве, а также авторы парсеров (Reducto, Mistral OCR, Docling, Chandra).
- **Почему даст рост:** Главный бенчмарк парсинга, ParseBench с 56 системами, ведёт конкурент LlamaIndex, и первое место там у LlamaParse Agentic. OmniDocBench покрывает академические страницы. Кто владеет вертикальной метрикой, тот задаёт поле сравнения, и её цитируют в каждом RFP. Каждая строка лидерборда ведёт на Nace. Условие одно: публиковать честно, даже если Nace не первый.
- **ICE:** Impact 4/5 · Confidence 3/5 · Ease 2/5
- **Проверить:** ParseBench: 668 звёзд, лидерборд на parsebench.ai и Kaggle, 56 систем (https://github.com/run-llama/ParseBench, https://www.llamaindex.ai/blog/parsebench). OmniDocBench: 2 215 звёзд, 1 651 страница (https://github.com/opendatalab/OmniDocBench). Вертикальные страницы Nace, включая construction G702/G703 и logistics BOL: https://www.nace.ai/llms.txt.

### 7. `drex-tune`: своя decision-модель на открытых весах за вечер
- **Как работает:** CLI или Colab сначала размечает CSV через Drex Max и показывает в терминале только неуверенные строки (p 0.35–0.65), их размечает человек. Потом идёт LoRA-дообучение Drex 2.0, экспорт в GGUF/Q4 для Kapitsa или Ollama и публикация на HF с `base_model: nace-ai/drex-v2.0`.
- **Для кого:** ML-инженеры в банках, медицине и госсекторе, которым нужен on-prem, а также сообщество файнтюнеров на HF: у базовой Qwen3.6-35B-A3B 567 файнтюнов.
- **Почему даст рост:** Сейчас в дереве Drex 2.0 ноль файнтюнов и 323 загрузки в месяц. Каждый новый файнтюн даёт карточку модели со ссылкой на Nace, как это было в экосистеме Llama. Разметка через Drex Max расходует API-кредиты, а свою модель потом естественно вести к on-prem и air-gapped контракту.
- **ICE:** Impact 3/5 · Confidence 3/5 · Ease 3/5
- **Проверить:** Лицензия Open RAIL-M, 323 загрузки за месяц, 3 квантизации, гайда по файнтюну нет, Q8 весит около 37 GB (https://huggingface.co/nace-ai/drex-v2.0). Отдельно надо проверить в LICENSE, разрешены ли производные модели. Affine Q4 и запуск через Kapitsa: https://github.com/nace-ai/kapitsa.

### 8. `threeway`: open-source библиотека для three-way match (invoice / PO / receipt)
- **Как работает:** `pip install threeway` даёт ядро сопоставления на чистом Python с допусками и очередью исключений. Как экстрактор подключается Perception: строки трёх документов со ссылкой на страницу. Drex оценивает каждое сопоставление: вопрос `choice` по строкам PO и `noul` «в допуске?». Исключения уходят на ревью вместе с вероятностью.
- **Для кого:** Разработчики AP-автоматизации в финтехе, интеграторы ERP (Odoo, ERPNext) и внутренние финансовые IT-команды.
- **Почему даст рост:** Универсальной OSS-библиотеки для этой задачи нет: есть только Odoo-модули, в основном под OPL-1, и демо-проекты. У Nace уже есть SEO-статья про three-way matching, и библиотека превращает её чтение в установку пакета. Это вертикальная точка входа, которая ведёт к Drex Max Finance и enterprise-сделкам в бухгалтерии.
- **ICE:** Impact 3/5 · Confidence 4/5 · Ease 4/5
- **Проверить:** Статья Nace без кода и репозитория: https://www.nace.ai/blog/three-way-matching. Существующие решения: Odoo-модули (https://apps.odoo.com/apps/modules/18.0/oe_finance_triple_match) и демо p2p-lifecycle-simulator (https://awesome.ecosyste.ms/projects/github.com%2Fitsbrianhughes%2Fp2p-lifecycle-simulator). В организации nace-ai такой библиотеки нет (https://github.com/nace-ai).
