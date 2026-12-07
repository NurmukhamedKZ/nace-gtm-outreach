# Альтернативные каналы

### 1. Drex 2.0 в задаче zero-shot-classification на Hugging Face + Nace как Inference Provider
- **Как работает:** У `nace-ai/drex-v2.0` не задан `pipeline_tag`, поэтому модели нет в фильтре задачи zero-shot-classification. Там лидирует `facebook/bart-large-mnli` с 3.37M загрузок в месяц, а у Drex всего 323. Ставим тег (выбор из вариантов с вероятностями и есть zero-shot-классификация), регистрируем Nace как Inference Provider и подключаем виджет на странице модели к console.nace.ai. Тогда Drex можно попробовать прямо в браузере, а платный трафик идёт через HF-токен.
- **Для кого:** ML-инженеры, которые до сих пор классифицируют тикеты, интенты и документы через BART-MNLI/DeBERTa-NLI и ищут модели по задаче, а не по бренду.
- **Почему даст рост:** Кто открывает список задачи, уже хочет «варианты → вероятности», а Drex встаёт рядом с BART как его прямая замена с точностью LLM. Inference Provider превращает 3 млн ежемесячных загрузок в этой нише в платные вызовы API без регистрации на сайте Nace.
- **ICE:** Impact 4/5 · Confidence 4/5 · Ease 4/5
- **Проверить:** `pipeline_tag` у модели отсутствует, теги `zero-shot` и `classification` есть, на странице «Not deployed by any provider» (https://huggingface.co/api/models/nace-ai/drex-v2.0, https://huggingface.co/nace-ai/drex-v2.0). Топ задачи и 1 092 модели в ней: https://huggingface.co/models?pipeline_tag=zero-shot-classification&sort=downloads. Как стать провайдером (PR в huggingface.js и huggingface_hub): https://huggingface.co/docs/inference-providers/en/register-as-a-provider. Нужно уточнить, поддерживает ли HF задачу zero-shot-classification у внешних провайдеров.

### 2. AWS Marketplace, категория «AI Agents and Tools»: покупка из AWS-коммита, в том числе агентами
- **Как работает:** Выставить две позиции. Первая: SaaS-листинг API (Drex Max и Document Intelligence) с оплатой по использованию. Вторая: контейнер или SageMaker-пакет Drex 2.0 для развёртывания в аккаунте клиента, ведь деплой в AWS клиента у Nace уже есть. В листинг добавить отчёт SOC 2 Type II через Vanta или Drata: AWS подключает их, чтобы проверка безопасности шла прямо в Marketplace.
- **Для кого:** банки, кредитные союзы, страховщики и Big Four, у которых есть коммит по AWS EDP и запрет на новых вендоров в обход закупок.
- **Почему даст рост:** Сделка закрывается через уже согласованный договор с AWS и списывается с коммита, поэтому цикл в 3–6 месяцев с юристами и security review сокращается. С ноября 2026 закупочные агенты AWS сами подбирают и запускают пробные версии и pay-as-you-go продукты, а без листинга Nace они просто не найдут. Конкуренты Reducto и LlamaParse там уже есть.
- **ICE:** Impact 5/5 · Confidence 4/5 · Ease 3/5
- **Проверить:** Листинга Nace/Drex в AWS Marketplace поиск не нашёл. Reducto с покупкой из коммита и EDP: https://reducto.ai/blog/aws-marketplace-reducto. LlamaParse: https://www.llamaindex.ai/services/document-ai-aws-marketplace. Категория: https://aws.amazon.com/marketplace/solutions/ai-agents-and-tools, https://aws.amazon.com/about-aws/whats-new/2025/07/ai-agents-tools-aws-marketplace. Агенты-закупщики и Vanta/Drata: https://fortune.com/2026/11/19/aws-marketplace-rolls-out-ai-agents-to-shop-for-software-autonomously/. Затем то же сделать в Azure Marketplace (деплой в Azure тоже есть).

### 3. Document Intelligence на ParseBench и IDP Leaderboard с осью «цена за 1 000 страниц»
- **Как работает:** Прогнать Perception через открытый код ParseBench (LlamaIndex, 155 участников) и IDP Leaderboard (Nanonets, docext), затем подать результаты через PR или issue с запросом на оценку. В заявке подчеркнуть $7 за 1 000 страниц: Agentic Plus у LlamaParse, лидер ParseBench, стоит от $31.25.
- **Для кого:** команды, которые выбирают парсер для счетов, кредитных досье или страховых форм и открывают лидерборд раньше, чем сайт вендора.
- **Почему даст рост:** Сейчас Nace сравнивает себя с LlamaParse на собственном Parse Index, и покупатель такое сравнение не принимает всерьёз. Строчка на чужом лидерборде рядом с Reducto (70.87) и Mistral OCR (58.38) работает как независимая проверка. Кроме того, отсюда эти цифры берут обзорные статьи и LLM-ответы.
- **ICE:** Impact 4/5 · Confidence 3/5 · Ease 4/5
- **Проверить:** На странице ParseBench Nace не упоминается: https://www.llamaindex.ai/blog/best-ocr-models, https://www.parsebench.ai, код в https://github.com/run-llama/ParseBench. Формат IDP Leaderboard (запрос на оценку через GitHub): https://nanonets.com/blog/idp-leaderboard-1-5/, https://benchmarking.nanonets.com/. Риск: каждый лидерборд ведёт конкурент (статья https://artifex.com/blog/the-benchmark-creator-is-almost-always-on-the-podium), поэтому подавать стоит на оба сразу.

### 4. LLM-поиск: исправить данные агрегаторов, на которые ссылаются ChatGPT и Perplexity
- **Как работает:** На запрос «Drex vs Jev» поиск выдаёт сторонние агрегаторы, а не nace.ai. У BenchLM на странице Drex Max vs JevAct стоит «Insufficient shared evidence», 0 бенчмарков и «Coming soon» в строках JevBench, к тому же Drex Max ошибочно помечен как open weight. Блог OrcaRouter пишет, что Drex нет в его каталоге. Нужно отправить этим сайтам воспроизводимые прогоны JevBench, подать исправления через формы вроде «Suggest an edit» на infrabase и опубликовать на nace.ai `/compare/drex-vs-jev` и `/compare/nace-vs-llamaparse` со скриптом прогона.
- **Для кого:** инженеры, которые выбирают decision-модель вопросом в ChatGPT, Claude или Perplexity («чем заменить Jev?»), а не через Google.
- **Почему даст рост:** LLM-ассистенты пересказывают то, что находят на агрегаторах. Пока там «нет данных», ассистент не рекомендует Drex даже при совместимости с Jev в одну строку. Достаточно исправить пять-шесть страниц, чтобы изменились ответы на все похожие вопросы, а `llms.txt` у Nace уже есть.
- **ICE:** Impact 4/5 · Confidence 3/5 · Ease 5/5
- **Проверить:** https://benchlm.ai/compare/drex-max-vs-jevact (нет общих бенчмарков), https://www.orcarouter.ai/es/blog/d1-3-ultra-vs-drex-max-1-1 («no está en el catálogo»), https://infrabase.ai/inference-apis/nace-ai-drex (данные актуальны, есть форма правки), https://www.positioniseverything.net/jev-and-typesafe-alternatives-compatibility-migration-and-pricing-faq/ (FAQ об альтернативах Jev без Nace). `llms.txt`: https://nace.ai/llms.txt. На своих страницах не писать «#1»: в Artificial Analysis Decision Index Drex на 3-м месте.

### 5. Короткий курс DeepLearning.AI «Decision models для агентов»
- **Как работает:** Предложить DeepLearning.AI бесплатный курс на 1–1.5 часа, как уже сделали Chroma и Qodo: заменить вызов LLM-классификатора на decision-модель, откалибровать порог по вероятностям, направлять шаги агента через Drex Router. В ноутбуках использовать Drex 2.0 через Ollama, чтобы курс не зависел от API-ключа, а в последнем уроке перейти на hosted API с $5 кредита.
- **Для кого:** AI-инженеры и разработчики агентов, которые проходят короткие курсы DeepLearning.AI: 1.2M учащихся за 2025 год, 7M+ всего.
- **Почему даст рост:** Курс закрепляет «decision model» как отдельную категорию и привязывает её к Nace, как курс с Anthropic закрепил MCP. Ноутбуки на открытых весах снижают порог входа, а последний урок подводит к первому платному вызову.
- **ICE:** Impact 4/5 · Confidence 2/5 · Ease 2/5
- **Проверить:** Курсы с компаниями-партнёрами (Chroma, Qodo, Anthropic MCP): https://www.deeplearning.ai/courses?types=short_course. Охват: https://www.deeplearning.ai/blog/thank-you-for-learning-with-deeplearning-ai-this-year, https://www.deeplearning.ai/pricing-1. Публичного процесса подачи заявки нет, нужен контакт через инвестора (General Catalyst) или авторов курсов.

### 6. Agent skill «decide-with-drex» на skills.sh
- **Как работает:** Опубликовать в репозитории `nace-ai` SKILL.md. Скилл учит Claude Code, Codex и Cursor находить в коде места, где LLM просят ответить да/нет или выбрать из списка, и переписывать их на `nace-sdk` с порогом по вероятности. Ставится через `npx skills add nace-ai/skills`. Это не MCP-сервер: скилл меняет код пользователя, а не даёт агенту инструмент.
- **Для кого:** разработчики, которые ставят скиллы в coding-агентов. skills.sh отслеживает 45 000+ скиллов для 35+ агентов.
- **Почему даст рост:** Каждый запуск скилла переносит в продакшен-код пользователя ещё один вызов Nace, то есть даёт регулярное потребление, а не разовый тест. Рейтинг skills.sh строится по установкам, а в нише нет ни одного скилла про decision-модели или парсинг документов.
- **ICE:** Impact 3/5 · Confidence 4/5 · Ease 5/5
- **Проверить:** По запросу nace/drex на skills.sh ничего нет: https://skills.sh/?q=nace. Как работает рейтинг: https://www.skills.sh/docs, https://vercel.com/blog/introducing-skills, https://vercel.com/blog/building-a-self-driving-skills-sh-leaderboard. Отличие от занятой идеи «nace-mcp во всех MCP-реестрах»: здесь скилл, а не MCP.

### 7. Nace в GitHub Student Developer Pack
- **Как работает:** Подать заявку в партнёры Pack: студентам $50 API-кредитов и бесплатный Drex 2.0 через Ollama, плюс шаблон репозитория «агент, который играет в Lemmings на Drex» как стартовый проект для хакатонов.
- **Для кого:** более 1 млн студентов в программе, особенно участники хакатонов MLH, которым нужна дешёвая и быстрая модель для агентов и игр.
- **Почему даст рост:** Модель, которую выбирают на хакатоне, человек потом приносит на первую работу. Pack даёт Nace постоянную витрину рядом с крупными dev-инструментами, а цена в $0.03 за 1M токенов делает щедрый студенческий кредит почти бесплатным для Nace.
- **ICE:** Impact 3/5 · Confidence 3/5 · Ease 4/5
- **Проверить:** Условия партнёрства (инструмент для разработчиков, бесплатно для студентов, есть форма заявки): https://education.github.com/partners, https://education.github.com/pack. Охват: 1M+ по странице партнёров, 1.8M по блогу https://github.blog/developer-skills/github/the-github-student-developer-pack-delivers-200k-worth-of-tools-and-training-to-every-student.

### 8. Канал в кредитные союзы через Curql (отраслевая закупочная коллективка)
- **Как работает:** Подать Drex Max Finance (фрод, AML, андеррайтинг) в Curql Accelerate или на витрину VentureTech, сославшись на Mountain America Credit Union как действующего клиента. Предложить кредитным союзам Curql пилот в их облаке или air-gapped.
- **Для кого:** 160+ кредитных союзов, которые владеют Curql и покупают финтех, прошедший его отбор. У них маленькие ML-команды, строгий комплаенс и нет бюджета на GPT-класс для каждой транзакции.
- **Почему даст рост:** Кредитные союзы закупают через свои кооперативные структуры и доверяют рекомендациям друг друга. Одна точка входа открывает сотни однотипных клиентов с одинаковыми задачами (AML, авторизация карт), а Nace уже доказал, что работает у одного из них.
- **ICE:** Impact 4/5 · Confidence 2/5 · Ease 3/5
- **Проверить:** Curql, 50+ финтех-партнёров, Accelerate и VentureTech: https://www.cuinsight.com/companies/curql-collective/, https://www.cuinsight.com/press-release/curql-accelerate-launches-third-cohort-to-bring-emerging-fintech-to-credit-unions/. Инвестиция в AI-оркестрацию Uptiq: https://www.businesswire.com/news/home/20260217938964/en/Uptiq-Announces-Strategic-Investment-from-Curql-to-Accelerate-AI-Adoption-Across-Credit-Unions. Не проверено, входит ли Mountain America CU в Curql. Формального процесса онбординга вендоров не нашёл, VentureTech 2026 уже прошёл (16–18 ноября).
