# Open-source-экосистемы

Исходная точка (проверено 2026-12-07). Открытые веса Drex скачивают мало: у `nace-ai/drex-v2.0` 323 загрузки на HF, у конкурента `baselabs/mammoth-1` 16 979. Главная причина в трении: decision-модели уже поддерживаются в основных ветках llama.cpp, Ollama и vLLM, но Drex там нет. Он работает только на форках Nace (`nace-ai/llama.cpp`, 5 звёзд; `nace-ai/ollama`, 8 звёзд) и на Kapitsa. Поэтому почти все идеи ниже убирают шаг «склонируй форк и собери».

### 1. Drex в основной ветке llama.cpp через готовый путь Kev
- **Как работает:** в llama.cpp уже влит PR #29818 (2026-10-02) с `/v1/systemone` для laya, julia-1, lev, openjev и kev, и там же есть dev-доки «как добавить новую decision-модель». Python-рантайм Drex взят из Kev, поэтому PR от Nace сводится к поддержке ещё одного pointer head в конвертере (`drex.decision.type` в метаданных GGUF). Вместе с PR выкладываем `ggml-org/drex-v2.0-GGUF`, по образцу `ggml-org/Kev-4B-GGUF`.
- **Для кого:** пользователи llama.cpp (138k звёзд) и всё, что работает поверх него: LM Studio, llamafile, Jan, OpenClaw с локальным провайдером.
- **Почему даст рост:** запуск сводится к одной команде `llama-server -hf ggml-org/drex-v2.0-GGUF` вместо сборки форка. Проект можно не поддерживать отдельно: каждый новый релиз llama.cpp сам приносит Drex всем downstream-приложениям.
- **ICE:** Impact 5/5 · Confidence 4/5 · Ease 3/5
- **Проверить:** PR влит, Drex в списке нет: https://github.com/ggml-org/llama.cpp/pull/29818. Модель-карта Nace прямо пишет «Stock llama.cpp and Ollama cannot serve it»: https://huggingface.co/nace-ai/drex-v2.0-Q4_K_M. Провенанс от Kev: https://github.com/nace-ai/drex-decision-models (раздел License/NOTICE).

### 2. `ollama pull drex` в официальной библиотеке Ollama
- **Как работает:** в Ollama 0.35 есть `/v1/systemone`, но в библиотеке всего три decision-модели: `nimble` от Bespoke Labs и `tev1`/`tev1:0.8b` от Together AI. В блоге написано «More decision models are coming soon». Nace предлагает команде Ollama Drex v2.0 Q4_K_M (21 ГБ, MoE с ~3B активных параметров, Metal/CPU) как четвёртую модель, а форк `nace-ai/ollama` с capability `decision` переносит в основную ветку.
- **Для кого:** разработчики, которые пробуют модели через Ollama (189k звёзд), особенно владельцы Mac на 32–48 ГБ.
- **Почему даст рост:** в библиотеке Ollama сейчас нет Drex, а в поиске «drex» он не находится вовсе. Попадание в библиотеку даёт трафик с главной страницы и анонс в блоге. Сравнение с nimble-9B (91 мс в их же Pac-Man-демо) Drex выигрывает по Decision Index.
- **ICE:** Impact 5/5 · Confidence 3/5 · Ease 3/5
- **Проверить:** блог с моделями: https://ollama.com/blog/decision-models. Поиск «drex» ничего не даёт: https://ollama.com/search?q=drex. Форк: https://github.com/nace-ai/ollama. Зависит от идеи 1, потому что Ollama собирается на llama.cpp.

### 3. Довести внешний PR с Drex в vLLM и расширить его до v2.0/Max
- **Как работает:** в таблице structured-decision моделей vLLM есть Bison, Mammoth, Cloudflare Clef и Liquid d1, но нет Drex. Внешний контрибьютор `exceedzhang` 2026-11-26 открыл PR #70163 (`Qwen3_5ForDrex` для v1.5, 1580 строк), и тот застрял в ожидании запуска CI. Инженер Nace оставляет ревью с эталонными parity-тестами из `serve.py` и отдельным PR добавляет `Qwen3_5MoeForDrex` (v2.0) и Drex Max.
- **Для кого:** платформенные и ML-команды банков, страховых и госсектора, которые держат модели у себя на vLLM. Это те же покупатели, которым Nace продаёт деплой в AWS/Azure клиента и air-gapped-установку.
- **Почему даст рост:** строка `vllm serve nace-ai/drex-v2.0` в официальной документации vLLM становится входом в on-prem-продажи. Кто поднял open weights у себя, тот уже готовый лид на Drex Max и enterprise-деплой. Поддержать чужой PR вместо своего ещё и даёт хороший сигнал сообществу.
- **ICE:** Impact 4/5 · Confidence 4/5 · Ease 4/5
- **Проверить:** список поддерживаемых моделей: https://docs.vllm.ai/en/latest/models/structured_decisions_models/. PR: https://github.com/vllm-project/vllm/pull/70163 (open, ждёт `/ci run`).

### 4. Починить «безголовые» квантованные версии Drex от сообщества
- **Как работает:** штатный конвертер не переносит `head.pt`, поэтому в `mradermacher/drex-v2.0-GGUF` (642 загрузки) 34 660 610 688 параметров против 34 661 659 777 в официальном GGUF. Pointer head (~1M параметров) пропадает, и пользователь получает обычный чат-Qwen с именем Drex. Та же проблема, скорее всего, у `yan2026/drex-max-v1-GGUF` и `sergolsub/drex-v1.5-9B-MLX-4bit` (`library: mlx`, `qwen3_5_text`). Nace открывает обсуждения на этих HF-репо с объяснением и рабочей инструкцией, а после идеи 1 просит mradermacher/bartowski переквантовать. Заодно ставим у `nace-ai/drex-v2.0` `pipeline_tag` и `library_name`: сейчас там `None` и модели нет в фильтрах задач HF.
- **Для кого:** люди, которые находят модели через поиск HF и через квантовальщиков. Сейчас таких загрузок у сторонних GGUF больше, чем у оригинальной модели.
- **Почему даст рост:** каждая загрузка сломанной версии оставляет у пользователя впечатление «Drex не работает». Исправление превращает уже существующий трафик в рабочие запуски, а `pipeline_tag` выводит модель в каталог рядом с mammoth-1 (`text-classification`, 17k загрузок).
- **ICE:** Impact 3/5 · Confidence 4/5 · Ease 5/5
- **Проверить:** метаданные GGUF: https://huggingface.co/api/models/mradermacher/drex-v2.0-GGUF?expand[]=gguf и https://huggingface.co/api/models/nace-ai/drex-v2.0-Q4_K_M?expand[]=gguf. Пустой pipeline_tag: https://huggingface.co/api/models/nace-ai/drex-v2.0. Конкурент: https://huggingface.co/baselabs/mammoth-1. Отсутствие головы проверить, загрузив файл, а не только по разнице в параметрах.

### 5. Drex как стартовый чекпоинт для fine-tune в Kev и поддержка мейнтейнера
- **Как работает:** в `jaredpalmer/kev` (10.4k звёзд, 726 форков) есть `kev.train --init_from` и skill `kev-finetune`, который «находит вопросы, которые твой код уже задаёт Jev», и дообучает модель на Modal примерно за $1. Nace возвращает долг за взятый рантайм: присылает PR, после которого `--init_from nace-ai/drex-v2.0` проходит проверку base/head, плюс eval-прогоны на своих GPU для следующего поколения Kev.
- **Для кого:** команды, которые учат свои decision-модели на тикетах и правилах маршрутизации, а не берут готовый API. Это 726 форков Kev и пользователи skill в Claude Code/Codex.
- **Почему даст рост:** у Kev-27B 51 ГБ bf16 и нужна карта на 80 ГБ, а у Drex v2.0 всего ~3B активных параметров. Это довод выбрать Drex как базу, и тогда каждый fine-tune получает на HF `base_model: nace-ai/drex-v2.0` и пополняет дерево производных моделей. Проект при этом не форкается: Drex становится частью экосистемы Kev, а Kev перестаёт быть ему альтернативой.
- **ICE:** Impact 4/5 · Confidence 3/5 · Ease 3/5
- **Проверить:** README Kev (`--init_from`, kev-finetune, размеры моделей): https://github.com/jaredpalmer/kev. Поиск «drex» в issues/PR Kev ничего не дал. Автор сейчас VP Engineering в Cognition, поэтому до PR стоит обсудить идею в issue.

### 6. Drex-трек на community-лидерборде Decision Index на HF
- **Как работает:** на HF-лидерборде `multimodalart/jev-decision-index` (959 лайков, 366 моделей) Drex Max v1 стоит на 52-м месте (66.6), Drex v2.0 на 152-м, а топ-10 занимают community-fine-tune 31B-моделей. PR с Drex Max v1.1 (public 70.79) висит с 2026-10-27 без ответа, а у Drex Max в строке `weights_repo = None`. Нужно довести PR до мержа, проставить ссылки на открытые веса и объявить призы кредитами Nace за лучшую модель с `base_model` от Drex. В таблице лидерборда уже есть колонка `base_model`, так что авторство видно автоматически.
- **Для кого:** энтузиасты fine-tune, которые сейчас выводят Gemma 4 31B в топ (REAX, karpo, Copernicus и т.п.).
- **Почему даст рост:** чтобы попасть на лидерборд, нужно открыто выложить веса. Каждая такая производная модель становится публичной рекламой Drex как базы и тянет за собой квантованные версии и посты.
- **ICE:** Impact 3/5 · Confidence 3/5 · Ease 4/5
- **Проверить:** Space: https://huggingface.co/spaces/multimodalart/jev-decision-index. Данные доски: https://huggingface.co/datasets/multimodalart/decision-index-leaderboard. Висящий PR: https://github.com/apolinario/decision-index/pull/320.

### 7. Drex в Home Assistant: вопросы о доме по камерам с вероятностями
- **Как работает:** HACS-интеграция `AboveColin/HA-Jev` (92 звезды) уже умеет работать с провайдерами Jev, SubQ Snap, OpenRouter и «local server». PR добавляет пресеты «Nace Drex Max (hosted)» и «Drex v2.0 local». Drex Max понимает картинки, поэтому сенсоры вроде «ворота гаража открыты? → 0.97» работают прямо по снимку с камеры, а пост на community.home-assistant.io показывает это на примере.
- **Для кого:** аудитория Home Assistant (core 92k звёзд), в основном инженеры, которые потом приносят понравившиеся инструменты на работу.
- **Почему даст рост:** у Jev здесь тред на форуме и готовая интеграция, а у Drex свой козырь в мультимодальности и локальном запуске без ключа. Локальный режим работает для HA-аудитории как бесплатная воронка на открытых весах.
- **ICE:** Impact 2/5 · Confidence 4/5 · Ease 5/5
- **Проверить:** https://github.com/AboveColin/HA-Jev (строки README о провайдерах). Тред: https://community.home-assistant.io/t/jev-a-decision-model-for-home-assistant-sensors-automation-actions-and-an-assist-agent/1025669. Нужно проверить, что формат картинок у HA-Jev совместим с Drex Max.

### 8. Пример Drex в Label Studio: active learning на калиброванных вероятностях
- **Как работает:** в `HumanSignal/label-studio-ml-backend` есть примеры `bert_classifier`, `gliner`, `huggingface_llm`, `watsonx_llm` и `sklearn_text_classifier`, но нет ни одной decision-модели. Nace контрибьютит `examples/drex_decision`: Drex размечает `Choices` за один проход, его вероятность записывается в `score` предсказания, и аннотаторы сортируют задачи по неуверенности. Размечать вручную приходится только сомнительные случаи. Пример можно запускать с hosted API или с открытыми весами локально.
- **Для кого:** команды разметки в финансах, страховании и медицине, то есть в вертикалях Nace. Label Studio имеет 28.8k звёзд.
- **Почему даст рост:** LLM-примеры отдают текст без надёжной уверенности, а вероятности Drex с первого дня экономят часы разметки. Размеченные данные потом сами просятся в fine-tune (идея 5) и в продакшн на Drex API.
- **ICE:** Impact 3/5 · Confidence 4/5 · Ease 4/5
- **Проверить:** список примеров: https://github.com/HumanSignal/label-studio-ml-backend/tree/master/label_studio_ml/examples. Поиск PR по «jev», «decision model» и «systemone» в репо ничего не дал.

---
Уже занято или сделано Nace, поэтому в список не вошло: провайдер Drex Max в OpenClaw уже есть (https://docs.openclaw.ai/concepts/decision-models). PR провайдера в promptfoo открыт и ждёт ревью (https://github.com/promptfoo/promptfoo/pull/12000). Свои пакеты `langchain-nace`, `llama-index-nace`, `n8n-nodes-nace` и другие относятся к категории собственных инструментов.
