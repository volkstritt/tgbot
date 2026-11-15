"""Самопроверка окружения: python -m app.check

Проверяет по шагам: подключение к БД, наличие таблиц «Альфа-Курса», сборку индекса, поиск,
доступность LLM и токен Telegram. Ничего не отправляет пользователям.
"""
from __future__ import annotations

import asyncio
import sys

import aiohttp

from . import search
from .config import settings
from .db import connect
from .indexer import build_index
from .llm import LLM

OK, FAIL, WARN = "[ OK ]", "[FAIL]", "[WARN]"


async def main() -> int:
    failed = False
    try:
        db = await connect(settings)
        print(OK, "Подключение к БД и схема bot")
    except Exception as exc:  # noqa: BLE001
        print(FAIL, f"БД недоступна: {exc}")
        return 1
    try:
        counts = await db.catalog.fetchrow(
            'SELECT (SELECT count(*) FROM "Courses") AS courses, (SELECT count(*) FROM "Articles") AS articles'
        )
        print(OK, f"Таблицы «Альфа-Курса»: курсов {counts['courses']}, статей {counts['articles']}")
        await build_index(db, settings)
        stats = await db.store.fetchrow("SELECT (SELECT count(*) FROM bot.materials) AS m, (SELECT count(*) FROM bot.kb_chunks) AS c")
        print(OK, f"Индекс: материалов {stats['m']}, фрагментов базы знаний {stats['c']}")
        chunks, coverage, _ = await search.search_chunks(db.store, "как открыть ИП")
        status = OK if chunks and coverage > 0.7 else FAIL
        failed |= status == FAIL
        print(status, f"Поиск «как открыть ИП»: покрытие {coverage:.2f}, лучший источник — {chunks[0].title if chunks else 'нет'}")
    except Exception as exc:  # noqa: BLE001
        print(FAIL, f"Каталог/индекс: {exc!r}. Восстановлен ли бэкап в базу из DATABASE_URL?")
        failed = True

    llm = LLM(settings)
    if not llm.enabled:
        print(WARN, "LLM_API_KEY не задан: бот будет отвечать фрагментами базы знаний без генерации")
    else:
        reply = await llm.complete("Ответь одним словом.", "Скажи «работает».", max_tokens=20)
        print(OK if reply else WARN, f"LLM {settings.llm_base_url} [{', '.join(settings.llm_models)}]: {reply or 'нет ответа (ключ, лимит или сеть)'}")
    await llm.close()

    if not settings.bot_token:
        print(WARN, "BOT_TOKEN не задан: в Telegram бот не запустится, но доступен консольный режим — python -m app.console")
    else:
        try:
            connector = None
            if settings.telegram_proxy:
                from aiohttp_socks import ProxyConnector
                connector = ProxyConnector.from_url(settings.telegram_proxy)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), trust_env=True, connector=connector) as session:
                async with session.get(f"https://api.telegram.org/bot{settings.bot_token}/getMe") as resp:
                    data = await resp.json(content_type=None)
            if data.get("ok"):
                print(OK, f"Telegram: бот @{data['result']['username']}")
            else:
                print(FAIL, f"Telegram отклонил токен: {data.get('description')}")
                failed = True
        except Exception as exc:  # noqa: BLE001
            print(FAIL, f"Telegram API недоступен ({type(exc).__name__}): нужен VPN или TELEGRAM_PROXY в .env. "
                  "Без Telegram бота можно проверить в консоли: python -m app.console")
            failed = True
    await db.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
