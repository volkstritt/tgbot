"""Консольный режим: python -m app.console

Тот же бот (те же обработчики, база и поиск), но вместо Telegram — терминал.
Нужен, когда api.telegram.org недоступен или нет токена: можно пройти все сценарии локально.
Сообщения бота печатаются в консоль, кнопки пронумерованы — введите номер, чтобы «нажать».
"""
from __future__ import annotations

import asyncio
import datetime as dt
import html
import itertools
import logging
import re
import sys
from typing import Any

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (AnswerCallbackQuery, DeleteMessage, EditMessageReplyMarkup, EditMessageText,
                             SendChatAction, SendMessage, TelegramMethod)
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update, User

from .__main__ import build_dispatcher, prepare_index
from .config import settings
from .db import connect
from .llm import LLM
from .scheduler import process_due

CONSOLE_USER_ID = 1  # «Telegram ID» консольного пользователя
_TAG = re.compile(r"<[^>]+>")
_LINK = re.compile(r'<a href="([^"]+)">(.*?)</a>', re.S)


def _plain(text: str | None) -> str:
    """HTML-разметка Telegram → обычный текст для терминала."""
    text = _LINK.sub(lambda m: f"{m.group(2)} ({m.group(1).split('?utm_')[0]})", text or "")
    return html.unescape(_TAG.sub("", text))


class ConsoleSession(BaseSession):
    """Вместо отправки в Telegram печатает сообщения и запоминает кнопки."""

    def __init__(self) -> None:
        super().__init__()
        self.ids = itertools.count(1000)
        self.buttons: list[tuple[str, Message | None, str]] = []  # (тип, сообщение, callback_data или текст)
        self.messages: dict[int, Message] = {}

    async def close(self) -> None: ...

    async def stream_content(self, *args: Any, **kwargs: Any):  # pragma: no cover
        yield b""

    def _message(self, bot: Bot, chat_id: int, text: str, markup: Any, message_id: int | None = None) -> Message:
        inline = markup if isinstance(markup, InlineKeyboardMarkup) else None
        message = Message(message_id=message_id or next(self.ids), date=dt.datetime.now(dt.timezone.utc),
                          chat=Chat(id=chat_id, type="private"), text=text, reply_markup=inline,
                          from_user=User(id=0, is_bot=True, first_name="bot")).as_(bot)
        self.messages[message.message_id] = message
        return message

    def _show(self, message: Message, markup: Any, text: str | None) -> None:
        if text is not None:
            print(f"\n🤖 {_plain(text)}")
        for row in getattr(markup, "inline_keyboard", None) or []:
            parts = []
            for button in row:
                if button.url:
                    parts.append(f"[{button.text} → {button.url.split('?utm_')[0]}]")
                elif button.callback_data and button.callback_data != "noop":
                    self.buttons.append(("callback", message, button.callback_data))
                    parts.append(f"[{len(self.buttons)}] {button.text}")
                elif button.text.strip():
                    parts.append(button.text)
            if parts:
                print("     " + "   ".join(parts))
        for row in getattr(markup, "keyboard", None) or []:  # главное меню
            parts = []
            for button in row:
                self.buttons.append(("text", None, button.text))
                parts.append(f"[{len(self.buttons)}] {button.text}")
            print("     " + "   ".join(parts))

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None) -> Any:
        if isinstance(method, SendMessage):
            message = self._message(bot, int(method.chat_id), method.text, method.reply_markup)
            self._show(message, method.reply_markup, method.text)
            return message
        if isinstance(method, EditMessageText):
            message = self._message(bot, int(method.chat_id), method.text, method.reply_markup, method.message_id)
            self._show(message, method.reply_markup, method.text)
            return message
        if isinstance(method, EditMessageReplyMarkup):
            old = self.messages.get(method.message_id)
            message = self._message(bot, int(method.chat_id), old.text if old else "", method.reply_markup, method.message_id)
            if method.reply_markup:
                self._show(message, method.reply_markup, None)
            return message
        if isinstance(method, AnswerCallbackQuery):
            if method.text:
                print(f"\n💬 {method.text}")
            return True
        if isinstance(method, (DeleteMessage, SendChatAction)):
            return True
        raise NotImplementedError(type(method).__name__)


async def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    try:
        db = await connect(settings)
        await prepare_index(db)
    except RuntimeError as exc:
        print(f"Ошибка: {exc}")
        sys.exit(1)
    llm = LLM(settings)

    session = ConsoleSession()
    bot = Bot("1:console", session=session, default=DefaultBotProperties(parse_mode="HTML"))
    dp = build_dispatcher(db, llm, MemoryStorage())

    user = User(id=CONSOLE_USER_ID, is_bot=False, first_name="Console")
    chat = Chat(id=CONSOLE_USER_ID, type="private")
    counter = itertools.count(1)

    async def reminders() -> None:
        """Планировщик работает и в консоли: напоминания печатаются, когда наступает их время."""
        while True:
            try:
                await process_due(bot, db, settings, only_telegram_id=CONSOLE_USER_ID)
            except Exception:  # noqa: BLE001
                logging.exception("Ошибка планировщика")
            await asyncio.sleep(min(settings.scheduler_interval, 10))

    task = asyncio.create_task(reminders())
    print("Консольный режим «Альфа-Ассистента». Telegram не используется.")
    print("Пишите сообщения как в чате; чтобы нажать кнопку, введите её номер. Выход — /exit или Ctrl+C.")
    print("LLM: " + ("включена" if llm.enabled else "ключ не задан — ответы фрагментами базы знаний"))

    async def feed(**kwargs: Any) -> None:
        await dp.feed_update(bot, Update(update_id=next(counter), **kwargs))

    await feed(message=Message(message_id=next(counter), date=dt.datetime.now(dt.timezone.utc), chat=chat, from_user=user, text="/start"))
    try:
        while True:
            try:
                line = (await asyncio.to_thread(input, "\n> ")).strip()
            except EOFError:
                break
            if not line:
                continue
            if line in ("/exit", "/quit"):
                break
            buttons, session.buttons = session.buttons, []
            if line.isdigit() and 1 <= int(line) <= len(buttons):
                kind, message, value = buttons[int(line) - 1]
                if kind == "callback":
                    call = CallbackQuery(id=str(next(counter)), from_user=user, chat_instance="console", message=message, data=value)
                    await feed(callback_query=call)
                    continue
                line = value
            await feed(message=Message(message_id=next(counter), date=dt.datetime.now(dt.timezone.utc), chat=chat, from_user=user, text=line))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await llm.close()
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print()
