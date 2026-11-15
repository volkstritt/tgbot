"""HTTP-вход для Vercel: вебхук Telegram и суточный cron.

Локальный запуск по-прежнему python -m app (long polling).
Этот модуль не опрашивает Telegram и не держит цикл планировщика.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
from dataclasses import dataclass

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.types import Update
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app.__main__ import build_dispatcher, ensure_index_for_webhook, prepare_index
from app.config import settings
from app.db import Database, connect
from app.fsm_storage import PostgresStorage
from app.llm import LLM
from app.scheduler import process_all_due

log = logging.getLogger("app.web")
app = FastAPI()

_lock = asyncio.Lock()


@dataclass
class Runtime:
    db: Database
    llm: LLM
    bot: Bot
    dp: object


_runtime: Runtime | None = None


def _same(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


async def get_runtime() -> Runtime:
    """Пул, бот и диспетчер живут, пока жив инстанс. На холодном старте создаются заново."""
    global _runtime
    if _runtime is not None:
        return _runtime
    async with _lock:
        if _runtime is not None:
            return _runtime
        if not settings.bot_token:
            raise RuntimeError("Не задан BOT_TOKEN")
        db = await connect(settings)
        llm = LLM(settings)
        session = AiohttpSession(proxy=settings.telegram_proxy) if settings.telegram_proxy else None
        bot = Bot(settings.bot_token, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        dp = build_dispatcher(db, llm, PostgresStorage(db.store))
        _runtime = Runtime(db=db, llm=llm, bot=bot, dp=dp)
        return _runtime


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> Response:
    secret = settings.webhook_secret
    header = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not secret or not _same(header, secret):
        return Response(status_code=401)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return Response(status_code=400)
    if not isinstance(payload, dict) or "update_id" not in payload:
        return Response(status_code=400)
    try:
        runtime = await get_runtime()
    except RuntimeError as exc:
        log.error("%s", exc)
        return Response(status_code=503)
    update_id = int(payload["update_id"])
    inserted = await runtime.db.store.fetchval(
        "INSERT INTO bot.telegram_updates (update_id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING update_id",
        update_id,
    )
    if inserted is None:
        return Response(status_code=200)
    try:
        await ensure_index_for_webhook(runtime.db)
        update = Update.model_validate(payload, context={"bot": runtime.bot})
        await runtime.dp.feed_update(runtime.bot, update)
    except Exception:
        log.exception("Не удалось обработать update %s", update_id)
        await runtime.db.store.execute("DELETE FROM bot.telegram_updates WHERE update_id = $1", update_id)
        return Response(status_code=500)
    return Response(status_code=200)


@app.get("/cron/daily")
async def cron_daily(request: Request) -> Response:
    secret = settings.cron_secret
    header = request.headers.get("authorization", "")
    if not secret or not _same(header, f"Bearer {secret}"):
        return Response(status_code=401)
    try:
        runtime = await get_runtime()
    except RuntimeError as exc:
        log.error("%s", exc)
        return Response(status_code=503)
    sent = await process_all_due(runtime.bot, runtime.db, settings)
    index_ok = True
    try:
        await prepare_index(runtime.db)
    except Exception:
        log.exception("Суточная сверка индекса не удалась")
        index_ok = False
    return JSONResponse({"sent": sent, "index_ok": index_ok})
