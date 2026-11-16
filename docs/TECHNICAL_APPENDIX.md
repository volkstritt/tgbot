# Техническое приложение

Опора для презентации: [PRESENTATION_TECHNICAL.md](PRESENTATION_TECHNICAL.md).
Какие команды реально выполнялись: [TESTING_REPORT.md](TESTING_REPORT.md).

Статусы ниже относятся к аудиту 16 ноября 2026 (Europe/Moscow):

- **реализовано** — есть в исходниках;
- **покрыто тестами** — есть тест, и в этой сессии юнит-набор прошёл; сквозные тесты в этой сессии не запускались, поэтому для них статус отдельно;
- **проверено вручную чтением** — файл прочитан, команда не запускалась;
- **в эксплуатации** — этот аудит живой контур не открывал; статус **не проверено**;
- **не реализовано или ограничено** — код явно отсекает случай.

Секреты, значения `.env` и строки подключения в этот файл не копировались.

## 1. Архитектура

```mermaid
flowchart TB
  subgraph ingress [Вход]
    tg[Telegram Bot API]
    poll["app/__main__.py main<br/>long polling"]
    asgi["asgi.py<br/>POST /telegram/webhook<br/>GET /cron/daily"]
  end
  subgraph core [Один диспетчер]
    dp["build_dispatcher"]
    mw[UserMiddleware]
    h[handlers]
  end
  subgraph data [Данные]
    pub["public: каталог Альфа-Курса<br/>только чтение"]
    botsch["схема bot"]
    idx["bot.materials и bot.kb_chunks"]
  end
  subgraph side [Внешние вызовы]
    llm["LLM.complete<br/>POST /chat/completions"]
    gh["GitHub Actions reminders.yml"]
    vcr["vercel.json cron 0 6 * * *"]
  end
  tg --> poll
  tg --> asgi
  poll --> dp
  asgi --> dp
  dp --> mw --> h
  h --> pub
  h --> botsch
  h --> idx
  h --> llm
  vcr --> asgi
  gh --> asgi
  asgi --> idx
```

| Узел | Ответственность | Кто вызывает | Вход | Выход | Технология | Предел |
| --- | --- | --- | --- | --- | --- | --- |
| Telegram Bot API | Доставка сообщений и кнопок | `Bot` aiogram | токен `BOT_TOKEN` или `TELEGRAM_BOT_TOKEN` | updates, `sendMessage` | HTTPS `api.telegram.org` | Локальный процесс сам опрашивает API. Вебхук и polling одновременно код не совмещает: это ограничение Telegram, в README оно повторено |
| aiogram 3.31.0 | Маршруты команд и кнопок | `build_dispatcher` | `Update` | сообщения и клавиатуры | `requirements.txt` | Локально состояние шагов — `MemoryStorage`. На вебхуке — `PostgresStorage` |
| `telegram_webhook` | Приём одного update | Telegram, если вебхук зарегистрирован | JSON, заголовок секрета | HTTP 200, 401, 400, 500, 503 | FastAPI | Секрет сравнивается через `hmac.compare_digest`. Пустой секрет даёт 401. Повторный `update_id` не обрабатывается |
| `cron_daily` | Просроченные напоминания и сверка индекса | Vercel Cron и workflow | `Authorization: Bearer` | JSON `sent`, `index_ok` | FastAPI | Ошибка индекса не отменяет уже посчитанное `sent` |
| `LLM.complete` | Один текстовый ответ | `qa.answer`, `recommend._llm_pick` | system, user, до двух прошлых реплик | строка или `None` | aiohttp, Chat Completions | Не больше двух HTTP-запросов. Третьей попытки нет |
| PostgreSQL | Каталог, профиль, индекс, напоминания | `asyncpg` | DSN из окружения | строки | PostgreSQL, в Compose образ 17 | Каталог не пишется обработчиками. Схему `bot` создаёт само приложение |
| Docker Compose | Локальные `db` и `bot` | человек командой из README | `.env`, файл бэкапа | контейнеры | `compose.yaml` | В этом аудите контейнеры не стартовали |
| Vercel | Хостинг ASGI и суточный cron | платформа, если проект задеплоен | переменные проекта | HTTP | `vercel.json`, `asgi.py` | Живой деплой не проверялся |
| Neon | Не выделен в коде | — | если хост указан в `DATABASE_URL` | тот же Postgres | нет пакета Neon в `requirements.txt` | Соединение не открывалось |
| GitHub Actions | Периодический GET cron | расписание или ручной запуск | секрет `CRON_SECRET` | код curl | `ubuntu-latest`, curl | Запуск workflow в этом аудите не делался |

## 2. Два потока

### 2.1. Обычное сообщение

Реализовано. Сквозной прогон в этой сессии не делался.

1. Локально `main` вызывает `dp.start_polling`. На Vercel `telegram_webhook` проверяет секрет, вставляет `update_id` в `bot.telegram_updates` и вызывает `dp.feed_update`.
2. `UserMiddleware` по `event_from_user.id` вызывает `repo.ensure_user` и кладёт `user_id`.
3. Команда или кнопка меню попадает в свой роутер (`app/handlers/__init__.py`: common, business, materials, courses, questions, notifications, fallback).
4. Свободный текст вне сценария обрабатывает `fallback`. Вопрос идёт в `qa.answer`.
5. `answer` маскирует контакты (`mask_pii`), ищет до 6 фрагментов (`search_chunks`). Покрытие: `0.6 * лучший фрагмент + 0.4 * покрытие трёх лучших` (`app/search.py`). Если одно слово из нескольких, покрытие не выше 0.4.
6. Если фрагментов нет или покрытие ниже 0.45, функция возвращает `no_answer` и `LLM.complete` не вызывает.
7. Иначе в пользовательский промпт кладутся только эти фрагменты, обезличенный профиль (`profile_summary`: сфера, стадия, команда, налоговый режим, задачи, интересы; без города и telegram id) и до двух предыдущих пар реплик.
8. Успешный текст разбирает `_parse` по меткам `STATUS` и `SOURCES`. Ссылки подставляются из базы (`_sources`), не из текста модели.
9. Если `complete` вернул `None`, пользователь видит до трёх фрагментов как есть (`_extractive`).
10. Необработанное исключение ловит `on_error` и отправляет текст ошибки с кнопками повтора и меню.

Короткая реплика-продолжение склеивается с прошлым вопросом только если покрытие ниже 0.7, лексем не больше четырёх и в запросе нет неизвестных слов (`answer` в `app/qa.py`).

### 2.2. Подбор курса из базы и LLM

Реализовано. На живой базе в этой сессии не запускалось. Юнит-тесты покрывают разбор статуса ответа и карточку платного курса, не весь этот путь.

1. `/searchcourses` или кнопка ведут по `COURSE_QUIZ` — четыре шага в `app/constants.py`.
2. `show_recommendations` читает профиль `repo.get_profile` и вызывает `recommend_courses`.
3. Запрос собирается из темы и ключевых слов цели. Поиск — `search_materials(..., kinds=["course"], limit=8)`.
4. Если фильтр цены ничего не дал, поиск повторяется без фильтра, и в ответе есть поясняющая пометка.
5. Если пользователь назвал тему, а лучшее покрытие ниже 0.3, список очищается: курсов нет.
6. При больше чем одном кандидате `_llm_pick` отдаёт модели нумерованный список. В системном тексте запрещены курсы вне списка и факты вне описаний.
7. Из ответа берутся строки вида `НОМЕР | причина`. Номер вне диапазона отбрасывается. Если пригодных строк меньше минимума из 3 и числа кандидатов, причины строит `_reason` из тем, уровня, сферы и признака «бесплатно».
8. `send_cards` показывает карточки и пишет показ в `bot.link_events` с источником `recommendation`.
9. Запись диалога: `repo.add_dialog`, сценарий `courses`.

Модель не выполняет SQL и не получает произвольный доступ к базе. Это видно по аргументам `_llm_pick`: на вход уже готовый текст списка.

## 3. LLM

| Свойство | Где в коде | Факт |
| --- | --- | --- |
| Провайдер по умолчанию | `Settings.llm_base_url` | `https://openrouter.ai/api/v1`, если переменная пуста |
| Модель по умолчанию | `Settings.llm_models` | `openrouter/free`, если `LLM_MODEL` пуст |
| Ключ | `LLM_API_KEY`, иначе `OPENROUTER_API_KEY` | без ключа и с адресом OpenRouter `llm_enabled` ложно |
| Запрос | `LLM.complete` | `POST {base}/chat/completions`, JSON: model, messages, max_tokens, temperature 0.2 |
| Контекст вопроса | `qa.answer` | system `SYSTEM_PROMPT`, user с блоком «БАЗА ЗНАНИЙ», профиль, вопрос, опционально `FOLLOWUP` |
| Контекст подбора | `_llm_pick` | отдельный system и список курсов; история диалога в `complete` не передаётся |
| Разбор | `_visible_text`, `_parse` | вырезаются блоки `<think>`; статус берётся из первой метки STATUS |
| Запасная модель | цикл `models[:2]` | второй запрос только если первый дал length, пусто, HTTP не 200, таймаут, сеть или плохой JSON |
| Повторы | `_MAX_REQUESTS = 2` | увеличения `max_tokens` нет. Оба запроса идут с тем же `max_tokens` |
| Особый параметр | только имя `particle-ai/particle-1:free` | в JSON добавляется `reasoning_effort=low` |
| Ошибка | `complete` → `None` | вопрос: показ фрагментов. Подбор: шаблон `_reason`, если кандидаты есть |
| Риск неточности | промпт запрещает факты вне фрагментов | код не сверяет каждое предложение ответа с фрагментом. Номера курсов вне списка отбрасываются. Ссылки и цены в карточках берутся из строки каталога (`app/render.py`, тест карточки) |

Промпты ниже скопированы из кода и секретов не содержат.

### Промпт ответа на вопрос

Источник: `SYSTEM_PROMPT` в `app/qa.py`.

```text
Ты — «Альфа-Ассистент», помощник предпринимателей на образовательной платформе «Альфа-Курс».

ГЛАВНОЕ ПРАВИЛО: отвечай только на основе фрагментов из блока «БАЗА ЗНАНИЙ». Не используй собственные знания
о законах, ставках, суммах, сроках и правилах — если этого нет во фрагментах, значит, ты этого не знаешь.
Не придумывай ссылки, названия материалов, цифры и примеры.

Первая строка ответа — строго одна из меток:
STATUS: ANSWER — фрагментов достаточно для ответа на вопрос;
STATUS: PARTIAL — фрагменты по теме есть, но на вопрос они отвечают лишь частично;
STATUS: CLARIFY — вопрос слишком общий или неоднозначный, нужно одно уточнение;
STATUS: NO_ANSWER — во фрагментах нет ответа на вопрос.
Вторая строка (для ANSWER и PARTIAL): SOURCES: номера использованных фрагментов через запятую.

Дальше — текст для пользователя:
• ANSWER / PARTIAL: сначала короткое объяснение сути простыми словами, затем основные составляющие,
  затем шаги по порядку (если они есть во фрагментах) и пример (только если он есть во фрагментах).
  Для PARTIAL в конце одной фразой скажи, чего в базе знаний не хватает.
• CLARIFY: один короткий уточняющий вопрос.
• NO_ANSWER: ничего не пиши.

Стиль: по-русски, на «ты», дружелюбно и по делу, до 1500 знаков. Без таблиц и ссылок; списки — через «•»,
выделение — **так**. Если известен профиль бизнеса, учитывай его (сфера, стадия, задачи), но не пересказывай.
```

Дополнение к уже заданному вопросу (`FOLLOWUP`):

- `detail`: объяснить тот же вопрос подробнее, по шагам, строго по фрагментам.
- `example`: пример только из фрагментов, иначе `STATUS: NO_ANSWER`.

### Промпт подбора курса

Источник: строка `system` в `_llm_pick`, `app/recommend.py`.

```text
Ты помогаешь предпринимателю выбрать курс на платформе «Альфа-Курс». Выбери из списка от 3 до 5 курсов,
которые лучше всего подходят под запрос, и расположи их от самого подходящего. Используй только курсы из
списка и только факты из их описаний. Не навязывай платные курсы, если бесплатный подходит не хуже.
Если подходящих меньше трёх — верни столько, сколько есть.
Формат ответа — строго по одной строке на курс, без вступления:
НОМЕР | одно предложение на «ты», почему этот курс подходит именно этому пользователю
```

Пользовательское сообщение собирается в той же функции: цель, тема после `mask_pii`, уровень, ситуация, предпочтение по цене, `profile_summary`, затем строки каталога.

## 4. База

### 4.1. Схема `bot`

Файл `app/sql/schema.sql`. Пишется при `connect`. Связи ниже есть в `REFERENCES`.

```mermaid
erDiagram
  users ||--o| user_profiles : "user_id"
  users ||--o{ dialog_history : "user_id"
  users ||--o{ notifications : "user_id"
  users ||--o{ answer_feedback : "user_id"
  dialog_history ||--o{ answer_feedback : "dialog_id"
  users ||--o{ link_events : "user_id"
  users {
    bigint id PK
    bigint telegram_id UK
    boolean notifications_enabled
  }
  user_profiles {
    bigint user_id UK_FK
    text timezone
    text business_area
    text business_stage
    text team_size
    text_array business_tasks
    text_array learning_interests
    text tax_regime
  }
  notifications {
    bigint id PK
    text status
    timestamptz next_notification_datetime
    text repeat_type
  }
  dialog_state {
    bigint bot_id PK
    bigint chat_id PK
    bigint user_id PK
  }
  telegram_updates {
    bigint update_id PK
  }
  meta {
    text key PK
    text value
  }
```

`bot.dialog_state`, `bot.telegram_updates` и `bot.meta` внешних ключей на `bot.users` в этом файле не имеют. `dialog_state.user_id` — часть ключа хранилища aiogram, не доказанная ссылка на `bot.users.id`.

Индексы схемы `bot`:

- `ix_dialog_history_user` по `(user_id, created_at DESC)`;
- `ix_notifications_due` по `next_notification_datetime` где `status = 'active'`;
- `ix_notifications_sending` по `updated_at` где `status = 'sending'`;
- `ix_notifications_user` по `user_id`;
- `ix_link_events_material` по `(material_id, created_at)`.

Чтение и запись, по назначению таблиц в коде:

| Таблица | Кто пишет | Кто читает |
| --- | --- | --- |
| `users`, `user_profiles` | `app/repo.py` из сценария знакомства и профиля | middleware, подбор, вопросы, напоминания |
| `dialog_history` | `add_dialog` | история не подмешивается в LLM из этой таблицы напрямую: вопросы держат последние реплики в состоянии диалога |
| `notifications` | сценарий напоминаний и `scheduler.py` | `_DUE_SQL` |
| `answer_feedback` | оценка ответа | отчётности в коде сверх записи не разбиралось отдельно |
| `link_events` | показ ссылки, в том числе напоминание | воронка описана в README; внешняя аналитика платформы кодом бота не читается |
| `dialog_state` | `PostgresStorage` | только вебхук |
| `telegram_updates` | `telegram_webhook` | тот же обработчик, `ON CONFLICT DO NOTHING` |
| `meta` | индекс, ключи подписки | `load_subscription` |

### 4.2. Индекс поиска

`build_index` в `app/indexer.py` читает каталог и заполняет новые таблицы, затем создаёт GIN по `tsv`:

- `ix_materials_tsv`, `ix_materials_id`;
- `ix_kb_chunks_tsv`, `ix_kb_chunks_material`.

Вектор материала: русский `to_tsvector`, веса A заголовок, B темы и теги, C описание. Вектор фрагмента: A заголовок и раздел, C текст.

Исходные таблицы, которые индекс читает (имена из SQL внутри `indexer.py`): `Courses`, `Articles`, `Documents`, `Glossary`, `Webinars`, `Podcasts`, `Calculators`, `Lessons`, вложения `*EmbedItems`, `ContentSettings` и связи тем, тегов и отраслей, типы курсов, подписки, тарифы, авторы, `RecommendedItems`, `CourseQuestions`, `CourseInfoBindings`, `CourseLessonBindings`, подписки вебинаров и подкастов, `Subscription`, `SubscriptionTariffs`. Их DDL в репозитории нет: они приходят с бэкапом. Полную ER-диаграмму каталога по репозиторию построить нельзя.

Тексты уроков добавляются только если курс бесплатный и не закрытый. Карточка «О курсе» добавляется для любого доступа.

Загрузка локально: `db/init/01_restore.sh` берёт первый `*.backup` или `*.dump` из каталога, смонтированного как `/backup`, и вызывает `pg_restore`. Повторно скрипт entrypoint Postgres выполняется только на пустом томе. Это написано в комментарии скрипта.

### 4.3. Neon и локальная база

Локальный Compose задаёт сервису `bot` переменные `DB_HOST=db`, порт 5432, имя и пользователя из `POSTGRES_*` (`compose.yaml`). Образ `postgres:17`. Порт наружу: `127.0.0.1:${DB_PUBLISH_PORT:-5432}`.

Внешний хост, включая Neon, кодом не назван. `config._dsn` берёт `DATABASE_URL` либо собирает URI из `DB_HOST` / `POSTGRES_HOST` и соседних полей. `db._split_ssl` убирает `sslmode` и `channel_binding` из строки для asyncpg. Значения `require` и соседние, кроме `disable`, `allow` и `prefer`, включают `ssl=True`. Пул: `DB_POOL_MIN` и `DB_POOL_MAX`, по умолчанию 1 и 8. Ожидание готовности: `DB_WAIT_SECONDS`, по умолчанию 120.

Отдельная база бота — `BOT_DATABASE_URL` или поля с префиксом `BOT_`. Если её нет, схема `bot` создаётся в той же базе, что и каталог.

Этот аудит соединение не открывал и не различал локальный экземпляр и Neon по живому ответу сервера.

## 5. Напоминания

Реализовано.

| Режим | Функция | Как часто |
| --- | --- | --- |
| Локальный процесс | `run_scheduler` → `process_due` | сон `SCHEDULER_INTERVAL`, по умолчанию 30 секунд, одна пачка |
| HTTP | `cron_daily` → `process_all_due` | когда кто-то вызвал URL |

Выборка `_DUE_SQL`: пользователь с `notifications_enabled`, статус `active` и `next_notification_datetime <= now()`, либо `sending` старше двух часов и срок тоже прошёл. До 50 строк, `FOR UPDATE OF n SKIP LOCKED`.

Перед отправкой статус становится `sending`. `bot.send_message` шлёт текст `notification_text` и кнопки. После успеха `_mark_sent` пишет `last_sent_at`, следующий срок строго после текущего момента (`schedule.next_occurrence`) и статус `active`, либо `sent`, если следующего раза нет. Ошибка Telegram возвращает `active`. `TelegramForbiddenError` ещё выключает напоминания пользователя.

Часовой пояс в этой выборке не участвует. Он участвует при сохранении локального времени (`schedule.to_utc`, `first_occurrence`) и при расчёте следующего раза. Пояс профиля, иначе `DEFAULT_TIMEZONE` (`Europe/Moscow`).

`vercel.json` вызывает `/cron/daily` в 06:00 UTC раз в сутки. Workflow `.github/workflows/reminders.yml` вызывает полный URL из этого файла каждые 5 минут и вручную (`workflow_dispatch`). Заголовок берётся из секрета GitHub `CRON_SECRET` через переменную окружения. curl: `--fail --silent --show-error --max-time 30`. Параллельный запуск той же группы `reminders` запрещён, текущий не отменяется. Права: `contents: read`.

Сквозной тест `test_reminder_lifecycle` описывает создание, одну отправку, запрет повтора и отключение. В этой сессии он **не запускался**, потому что пишет в базу из настроек окружения.

## 6. Docker

`Dockerfile`: `python:3.12-slim`, `pip install -r requirements.txt`, копируется только каталог `app`, пользователь `bot`, команда `python -m app`.

`compose.yaml`: сервис `db` здоров, когда `pg_isready` успешен; `bot` ждёт `service_healthy`. Файл `.env` подключается к боту, но `DB_HOST` переопределяется на имя сервиса `db`.

`.dockerignore` не кладёт в контекст `.env`, дампы, ключи, кэш и каталог `db/`. Бэкап монтируется с хоста, а не запекается в образ.

Проверка в этой сессии: `docker compose config --quiet`, код 0. `docker compose up` не выполнялся.

## 7. Vercel и Telegram

`asgi.py` не опрашивает Telegram и не крутит `run_scheduler`. Это сказано в модульном комментарии и видно по коду.

Вебхук: метод POST, путь `/telegram/webhook`, заголовок `x-telegram-bot-api-secret-token`. Регистрацию `setWebhook` выполняет человек командой из README. Этот аудит команду не вызывал.

Токен получают у @BotFather и кладут в `BOT_TOKEN`. В репозитории токена нет.

Локальные сообщения приходят через long polling (`start_polling`). Сообщения на Vercel приходят телом webhook.

## 8. Переменные окружения

Имена, которые читает `app/config.py`. Значения не приводятся.

| Имя | Зачем |
| --- | --- |
| `BOT_TOKEN`, запасное `TELEGRAM_BOT_TOKEN` | токен Telegram |
| `TELEGRAM_PROXY` | прокси к API Telegram |
| `WEBHOOK_SECRET` | секрет вебхука |
| `CRON_SECRET` | секрет `GET /cron/daily` |
| `DATABASE_URL` или `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | каталог. Запасные имена хоста: `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` |
| `BOT_DATABASE_URL` или те же поля с префиксом `BOT_` | отдельная база бота |
| `DB_POOL_MIN`, `DB_POOL_MAX`, `DB_WAIT_SECONDS` | пул и ожидание |
| `LLM_API_KEY`, запасное `OPENROUTER_API_KEY` | ключ модели |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_TIMEOUT`, `LLM_ENABLED` | адрес, имена моделей через запятую, таймаут, выключатель |
| `SITE_BASE_URL`, `UTM_ENABLED` | ссылки |
| `DEFAULT_TIMEZONE`, `SCHEDULER_INTERVAL`, `INDEX_REFRESH_HOURS`, `LOG_LEVEL` | пояс, локальный планировщик, период индекса, логи |

Только Compose, не Python: `DB_PUBLISH_PORT`.

Образец без секретов: `.env.example`.

## 9. Тесты

Каталог `tests/`:

- `test_unit.py` — без базы и без Telegram. Подмена HTTP для LLM — классы `_Response` и `_Session` в этом файле. 30 функций `test_*`. В этой сессии все 30 прошли.
- `test_scenarios.py` — 6 сценариев на настоящей базе и с `FakeSession` вместо Telegram (`tests/harness.py`). LLM подменён классом `NoLLM`. Тесты удаляют пользователя `telegram_id` 999000999. **Не запускались.**
- Покрытие строк отдельной командой не снималось. Процент покрытия неизвестен.

Что юнит-тесты проверяют по именам: разбор даты и времени, следующий запуск напоминания, часовые пояса, маскирование контактов, профиль без идентификаторов, разбор статуса LLM, скрытие программы платного курса, переход на вторую модель при length, пустом ответе, HTTP 500, таймауте, ошибке JSON и сети, один запрос при одной модели, `reasoning_effort` только у Particle, а также перевод `PARTIAL` в ответ, когда вопрос просит перечень курсов и в выдаче есть карточки «О курсе».

Чего юнит-тесты не делают: не поднимают Postgres, не вызывают OpenRouter, не шлют сообщение в Telegram, не исполняют `recommend_courses` целиком.

## 10. Ограничения, подтверждённые кодом

- Лексический поиск не гарантирует синонимы вне словаря `expand_aliases` в `app/search.py`.
- Налоговые сроки в `app/taxes.py` — фиксированные даты из комментария к модулю; переносы выходных кодом не вычисляются.
- Незавершённый пошаговый диалог локального polling пропадает при перезапуске процесса.
- Напоминание ждёт ближайший вызов планировщика или cron.
- Качество формулировки зависит от модели, имя которой задаёт окружение. Боевой ответ модели в этом аудите не снимался.
- Пакеты aiogram, fastapi, aiohttp-socks и tzdata в системном Python 3.14.5 этой машины не установлены. Образ Docker их ставит при сборке. Сборка образа не запускалась.
