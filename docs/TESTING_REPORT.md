# Отчёт о проверках

Дата сессии: 16 ноября 2026 (Europe/Moscow).
Презентация: [PRESENTATION_TECHNICAL.md](PRESENTATION_TECHNICAL.md).
Устройство кода: [TECHNICAL_APPENDIX.md](TECHNICAL_APPENDIX.md).

Команды ниже выполнены в каталоге репозитория. Вывод, в котором могли быть секреты, не печатался: `docker compose config` запускался с `--quiet`. Файл `.env` не читался.

## Среда

| Инструмент | Версия из вывода команды | Где зафиксировано |
| --- | --- | --- |
| Python, которым шли тесты | 3.14.5 | `python --version` |
| Python проекта | 3.12 | `.python-version`, `Dockerfile` `python:3.12-slim` |
| pytest | 9.2.0 | `python -m pytest --version` и `requirements-dev.txt` |
| Docker Compose | v5.7.0 | `docker compose version` |
| Виртуальное окружение `.venv` | нет в каталоге | проверка пути в предыдущей сессии того же дня; в этой команде пакеты смотрелись у системного `python` |

Установлено в этом интерпретаторе (`python -m pip show`): aiohttp 3.14.5, asyncpg 0.32.0, python-dotenv 1.2.4, pytest 9.2.0.

Не найдено тем же выводом: aiogram, aiohttp-socks, fastapi, tzdata. В `requirements.txt` они закреплены. Образ Docker ставит файл целиком, но образ в этой сессии не собирался.

## Команды

```text
python --version
python -m pytest --version
python -m compileall -q app asgi.py
python -m pytest -q tests/test_unit.py --tb=no
docker compose version
docker compose config --quiet
python -m pip show aiogram aiohttp aiohttp-socks asyncpg fastapi python-dotenv tzdata pytest
```

`tests/test_scenarios.py` не запускался. `docker compose up` не запускался. `python -m app` и `python -m app.check` не запускались.

## Список тестов

### Юнит, `tests/test_unit.py`

Запущены. Зависимости подменены внутри файла, база не нужна.

1. `test_parse_date`
2. `test_parse_time`
3. `test_extract_title_and_repeat`
4. `test_next_occurrence`
5. `test_first_occurrence_not_in_past`
6. `test_timezones`
7. `test_html_and_chunks`
8. `test_mask_pii`
9. `test_profile_summary_has_no_identifiers`
10. `test_parse_llm_answer`
11. `test_paid_course_card_hides_details`
12. `test_llm_length_moves_to_second_model`
13. `test_llm_empty_moves_to_second_model`
14. `test_llm_returns_stop_without_second_model`
15. `test_llm_two_failures_return_none`
16. `test_llm_http_500_moves_to_second_model`
17. `test_llm_timeout_moves_to_second_model`
18. `test_course_list_partial_becomes_answer`
19. `test_course_list_without_cards_stays_partial`
20. `test_informational_partial_stays_partial`
21. `test_course_list_answer_stays_answer`
22. `test_course_list_no_answer_stays_no_answer`
23. `test_llm_single_model_makes_one_request`
24. `test_llm_json_error_moves_to_second_model`
25. `test_llm_particle_sends_low_reasoning_effort`
26. `test_llm_ernie_and_other_models_omit_reasoning_effort`
27. `test_llm_particle_length_moves_to_second_model`
28. `test_llm_particle_http_400_moves_to_second_model`
29. `test_llm_particle_two_failures_return_none`
30. `test_llm_network_error_moves_to_second_model`

Вывод pytest:

```text
..............................                                           [100%]
30 passed in 0.44s
```

Код выхода pytest: 0. Падений нет. Пропущенных тестов в этом выводе нет.

### Сквозные, `tests/test_scenarios.py`

Не запускались. Они вызывают `dbm.connect` и удаляют строки `bot.users`. Это запись в ту базу, которая задана окружением. Для аудита это запрещено.

Имена, только как список файла:

1. `test_start_is_idempotent`
2. `test_onboarding_saves_and_resumes`
3. `test_question_from_knowledge_base_and_unknown`
4. `test_material_search_and_not_found`
5. `test_course_recommendation`
6. `test_reminder_lifecycle`

Их результат неизвестен. Называть их успешными нельзя.

## Таблица проверок

| Проверка | Что проверяет | Метод | Результат | Комментарий |
| --- | --- | --- | --- | --- |
| Синтаксис `app` и `asgi.py` | файлы компилируются | `python -m compileall -q` | PASS | код выхода 0, вывод пустой |
| Юнит-тесты | даты, пояс, PII, карточка, разбор LLM, запасная модель | pytest, подмена HTTP | PASS | 30 passed, 0.44s, код 0 |
| Конфиг Compose | файл собирается | `docker compose config --quiet` | PASS | код 0. Содержимое не печаталось |
| Наличие пакетов | импорт окружения, не сборка образа | `pip show` | PARTIAL | 4 пакета из `requirements.txt` в этом Python не установлены |
| Сквозные сценарии | старт, профиль, вопрос, поиск, курс, напоминание на живой базе | pytest + Postgres | NOT RUN | пишут в базу |
| Сборка и старт Docker | образ и polling | `docker compose up` | NOT RUN | бот начал бы опрос Telegram |
| `python -m app.check` | база, индекс, LLM, `getMe` | скрипт | NOT RUN | ходит в базу, LLM и Telegram |
| Вебхук и cron | HTTP боевого URL | curl | NOT RUN | менять вебхук и слать сообщения нельзя |
| Покрытие строк | доля кода | coverage.py | NOT RUN | инструмента в прогоне не было |
| Версия Python 3.12 | совместимость образа | запуск в контейнере | NOT RUN | тесты шли на 3.14.5 |

## Что удалось

- Все 30 юнит-тестов этого прогона прошли.
- Синтаксис проверенных файлов принят компилятором.
- Описание Compose не содержит ошибки, которую видит `config --quiet`.

## Что не прошло

Падений среди запущенных тестов нет. Отдельного FAIL нет.

PARTIAL — неполная установка зависимостей на интерпретаторе, которым запускались тесты. Это предел машины, не красный тест.

## Дефекты, которые видны без нового прогона

Это наблюдения по коду и по среде, не результаты упавшего теста.

- Юнит-тесты не импортируют aiogram, поэтому они зелёные даже когда aiogram не установлен. Полнота окружения ими не доказана.
- Сквозной набор есть в репозитории, но в этой сессии доказательств его прохождения нет.
- Процент покрытия неизвестен.
- Боевые Vercel, Neon, Telegram и GitHub Actions этим прогоном не подтверждались.

## Что не проверялось

Сценарии из `test_scenarios.py`: идемпотентный `/start`, продолжение знакомства, вопрос по базе и вопрос не из базы, поиск материала, подбор курса, жизненный цикл напоминания.

Также не проверялись: регистрация вебхука, ответ `GET /cron/daily`, восстановление бэкапа, отправка реального сообщения, качество ответа выбранной модели.

## Пределы среды

- Тесты шли не на Python 3.12 из Docker, а на Python 3.14.5.
- Нет `.venv` с полным `requirements.txt`.
- База из окружения могла быть внешней. Поэтому любые тесты с записью отключены заранее, даже если локальный Postgres тоже был бы доступен. Различить хост без чтения `.env` было нельзя, и `.env` не открывался.

## Готовность

Юнит-уровень и описание Compose готовы как доказательство этой сессии. Для передачи организаторам этого недостаточно как доказательства сквозного сценария: нужен прогон `tests/test_scenarios.py` на копии базы и один контрольный диалог в Telegram уже силами команды. Материалы презентации можно показывать, если рядом проговорено, что живой контур в этом отчёте не подтверждался.
