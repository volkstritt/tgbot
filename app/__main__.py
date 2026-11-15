"""Точка входа: python -m app"""
from __future__ import annotations

import asyncio
import logging
import sys

import asyncpg
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from . import render
from .config import settings
from .db import Database, connect
from .handlers import build_router
from .handlers.common import UserMiddleware
from .indexer import build_index
from .llm import LLM
from .scheduler import run_scheduler

log = logging.getLogger("app")

COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="business", description="Рассказать о своём бизнесе"),
    BotCommand(command="materials", description="Найти полезные материалы"),
    BotCommand(command="searchcourses", description="Подобрать курс"),
    BotCommand(command="questions", description="Задать вопрос"),
    BotCommand(command="notifications", description="Мои напоминания"),
    BotCommand(command="profile", description="Мой профиль"),
    BotCommand(command="help", description="Помощь и инструкция"),
    BotCommand(command="menu", description="Вернуться в меню"),
]


def build_dispatcher(db: Database, llm: LLM, storage) -> Dispatcher:
    """Общая сборка диспетчера для polling, консоли и вебхука."""
    dp = Dispatcher(storage=storage)
    dp["db"], dp["llm"] = db, llm
    dp.update.outer_middleware(UserMiddleware())
    dp.include_router(build_router())
    return dp


async def load_subscription(db: Database) -> None:
    rows = await db.store.fetch(
        "SELECT key, value FROM bot.meta WHERE key IN ('subscription_title', 'subscription_price')"
    )
    for row in rows:
        render.SUBSCRIPTION[row["key"].removeprefix("subscription_")] = row["value"]


async def prepare_index(db: Database) -> None:
    """Строит индекс; если бэкап «Альфа-Курса» ещё восстанавливается — ждёт появления таблиц."""
    deadline = asyncio.get_running_loop().time() + settings.db_wait_seconds
    while True:
        try:
            await build_index(db, settings)
            break
        except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError, asyncpg.UndefinedObjectError) as exc:
            if asyncio.get_running_loop().time() >= deadline:
                raise RuntimeError(
                    "В базе нет таблиц «Альфа-Курса». Проверь, что бэкап восстановлен в базу из DATABASE_URL."
                ) from exc
            log.warning("Таблицы «Альфа-Курса» пока не готовы (%s), жду…", exc)
            await asyncio.sleep(5)
    await load_subscription(db)


async def ensure_index_for_webhook(db: Database) -> None:
    """Собрать индекс только если его ещё нет. Устаревший индекс обновляет суточный cron."""
    ready = await db.store.fetchval(
        "SELECT to_regclass('bot.materials') IS NOT NULL AND to_regclass('bot.kb_chunks') IS NOT NULL"
    )
    if not ready:
        await prepare_index(db)
        return
    await load_subscription(db)


async def refresh_index_loop(db: Database) -> None:
    """Периодически сверяет индекс с базой платформы: изменённые и снятые с публикации материалы обновляются."""
    while True:
        await asyncio.sleep(settings.index_refresh_hours * 3600)
        try:
            await prepare_index(db)
        except Exception:  # noqa: BLE001
            log.exception("Не удалось обновить индекс")


async def main() -> None:
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    if not settings.bot_token:
        log.error("Не задан BOT_TOKEN. Скопируй .env.example в .env и укажи токен бота от @BotFather.")
        sys.exit(1)

    try:
        db = await connect(settings)
        await prepare_index(db)
    except RuntimeError as exc:
        log.error("%s", exc)
        sys.exit(1)
    llm = LLM(settings)
    if llm.enabled:
        log.info("LLM включена: %s, модели: %s", settings.llm_base_url, ", ".join(settings.llm_models))
    else:
        log.warning("LLM_API_KEY не задан — бот работает без генерации: отвечает фрагментами из базы знаний.")

    session = AiohttpSession(proxy=settings.telegram_proxy) if settings.telegram_proxy else None
    if session:
        log.info("Telegram API через прокси %s", settings.telegram_proxy.split("@")[-1])
    bot = Bot(settings.bot_token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = build_dispatcher(db, llm, MemoryStorage())

    tasks = [asyncio.create_task(run_scheduler(bot, db, settings))]
    if settings.index_refresh_hours > 0:
        tasks.append(asyncio.create_task(refresh_index_loop(db)))
    try:
        log.info("Подключаюсь к Telegram (api.telegram.org)…")
        while True:
            try:
                me = await bot.get_me(request_timeout=15)
                await bot.set_my_commands(COMMANDS)
                break
            except TelegramUnauthorizedError:
                log.error("Telegram отклонил BOT_TOKEN. Проверь токен в .env (его выдаёт @BotFather).")
                sys.exit(1)
            except TelegramNetworkError as exc:
                log.warning("api.telegram.org недоступен (%s). Повторю через 10 с — проверь интернет/VPN.", exc)
                await asyncio.sleep(10)
        log.info("Бот @%s запущен и принимает сообщения", me.username)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await llm.close()
        await bot.session.close()
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
