# Проверка бота на Windows 10 и Kali Linux

Два способа: через Docker (так бота будет запускать жюри) и без Docker (удобнее для разработки и отладки).
Перед любым способом нужны три вещи:

1. **Токен бота** — @BotFather → `/newbot`.
2. **Ключ LLM** (необязательно) — openrouter.ai → *Keys* → *Create key*.
3. **Файл бэкапа** `alfa_course_hackathon.backup`.

> Бэкап сделан `pg_dump` 17. `pg_restore` из PostgreSQL 16 и старше его не читает
> (`unsupported version (1.16) in file header`) — нужен PostgreSQL 17 или новее.

---

## Windows 10

### Способ А. Docker Desktop

1. Установите [Docker Desktop](https://www.docker.com/products/docker-desktop/) (при установке включите WSL 2)
   и [Git for Windows](https://git-scm.com/download/win). Запустите Docker Desktop и дождитесь статуса
   *Engine running*.
2. Откройте PowerShell:

   ```powershell
   git clone <адрес репозитория> tgbot
   cd tgbot
   copy C:\путь\к\alfa_course_hackathon.backup db\database\
   copy .env.example .env
   notepad .env
   ```

   В `.env` заполните `BOT_TOKEN`, `LLM_API_KEY`, а в `POSTGRES_PASSWORD` и `DB_PASSWORD` укажите один и тот же пароль.
3. Запустите:

   ```powershell
   docker compose up --build -d
   docker compose logs -f bot
   ```

   В логах должна появиться строка `Бот @... запущен`.
4. Самопроверка: `docker compose exec bot python -m app.check`.

Если в логах `db` ошибка `bad interpreter` или `\r: command not found` — файл `db\init\01_restore.sh`
сохранён с переводами строк Windows. Выполните `git config core.autocrlf false`, затем
`git checkout -- db/init/01_restore.sh`, после чего `docker compose down -v` и снова `up`.

### Способ Б. Без Docker

1. Установите [Python 3.12](https://www.python.org/downloads/windows/) (отметьте *Add python.exe to PATH*)
   и [PostgreSQL 17](https://www.postgresql.org/download/windows/) (запомните пароль пользователя `postgres`).
2. Восстановите бэкап (PowerShell; путь к PostgreSQL может отличаться):

   ```powershell
   $env:PGPASSWORD = "ваш_пароль"
   & "C:\Program Files\PostgreSQL\17\bin\createdb.exe" -U postgres courses_for_bu
   & "C:\Program Files\PostgreSQL\17\bin\pg_restore.exe" -U postgres -d courses_for_bu --no-owner --no-privileges C:\путь\к\alfa_course_hackathon.backup
   & "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -d courses_for_bu -c 'SELECT count(*) FROM \"Courses\"'
   ```

   Последняя команда должна вывести `37`. Сообщение `pg_restore: warning: errors ignored on restore`
   про схему `public` — не ошибка.
3. Подготовьте окружение:

   ```powershell
   cd tgbot
   py -3.12 -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements-dev.txt
   copy .env.example .env
   notepad .env
   ```

   В `.env`: `BOT_TOKEN`, `LLM_API_KEY`, `DB_HOST=localhost`, `DB_PASSWORD=ваш_пароль`.
   Если PowerShell не даёт активировать окружение, выполните один раз
   `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
4. Проверьте и запустите:

   ```powershell
   python -m app.check        # все строки должны быть [ OK ] (LLM — [WARN], если нет ключа)
   python -m pytest -q tests  # 17 passed
   python -m app              # бот работает, пока открыто окно; остановка — Ctrl+C
   ```

---

## Kali Linux

### Способ А. Docker

```bash
sudo apt update
sudo apt install -y docker.io docker-compose git
sudo systemctl enable --now docker
sudo usermod -aG docker $USER && newgrp docker

git clone <адрес репозитория> tgbot && cd tgbot
cp /путь/к/alfa_course_hackathon.backup db/database/
cp .env.example .env && nano .env      # BOT_TOKEN, LLM_API_KEY, POSTGRES_PASSWORD = DB_PASSWORD

docker compose up --build -d           # если команда не найдена: docker-compose up --build -d
docker compose logs -f bot             # ждём строку «Бот @... запущен»
docker compose exec bot python -m app.check
```

### Способ Б. Без Docker

```bash
sudo apt update
sudo apt install -y postgresql postgresql-client python3-venv git
pg_restore --version                   # должна быть версия 17 или новее
sudo systemctl enable --now postgresql

sudo -u postgres psql -c "ALTER USER postgres PASSWORD 'ваш_пароль'"
sudo -u postgres createdb courses_for_bu
sudo -u postgres pg_restore -d courses_for_bu --no-owner --no-privileges /путь/к/alfa_course_hackathon.backup
sudo -u postgres psql -d courses_for_bu -c 'SELECT count(*) FROM "Courses"'   # 37
```

Если `pg_restore` запускается от пользователя `postgres` и не может прочитать файл из домашней папки,
скопируйте бэкап в `/tmp`.

```bash
git clone <адрес репозитория> tgbot && cd tgbot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env && nano .env      # BOT_TOKEN, LLM_API_KEY, DB_HOST=localhost, DB_PASSWORD=ваш_пароль

python -m app.check                    # самопроверка
python -m pytest -q tests              # 17 passed
python -m app                          # запуск, остановка — Ctrl+C
```

---

## Что проверять руками в Telegram

Откройте своего бота и пройдите «Пошаговый сценарий проверки» из [README](../README.md#пошаговый-сценарий-проверки).
Минимальный набор на 3 минуты:

| Действие | Ожидаемый результат |
| --- | --- |
| `/start` | приветствие и меню из 7 кнопок |
| «Как открыть ИП онлайн?» | ответ по базе знаний, ссылки на `kurs.alfabank.ru`, вопрос «Удалось разобраться?» |
| «Как вырастить крокодила на ферме?» | «не нашёл достаточно информации… не хочу давать неподтверждённый ответ» |
| «Как мне всё это улучшить?» | уточняющий вопрос с кнопками |
| `/searchcourses` и 4 ответа | 3–5 курсов с «Почему подходит» и стоимостью |
| «напомни сегодня в ЧЧ:ММ проверить бота» (через 2 минуты) | вопрос о городе → подтверждение → в указанное время приходит «⏰ Напоминание!» |
| `/notifications` → «Отключить напоминания» → «Отключить все» | напоминания больше не приходят |

## Частые проблемы

- **`api.telegram.org недоступен`** — Telegram API не открывается из вашей сети. Варианты:
  - включить VPN на уровне системы (для Docker Desktop — *Resources → Proxies* или системный VPN);
  - указать в `.env` прокси: `TELEGRAM_PROXY=socks5://127.0.0.1:1080` (адрес своего прокси);
  - проверить бота без Telegram в консоли: `python -m app.console` — токен и доступ к Telegram не нужны.
- **`password authentication failed`** — пароль в `DB_PASSWORD` не совпадает с паролем PostgreSQL.
- **Порт 5432 занят** (локальный PostgreSQL и контейнер одновременно) — задайте в `.env`
  `DB_PUBLISH_PORT=5433`.
- **LLM не отвечает** — проверьте ключ и модель: `python -m app.check` покажет ответ модели или причину.
  Без LLM бот продолжает работать на поиске по базе знаний.
