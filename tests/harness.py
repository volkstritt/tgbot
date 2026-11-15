"""Мини-стенд: прогоняет сценарии бота без Telegram (поддельная сессия) на настоящей базе данных."""
from __future__ import annotations

import datetime as dt
import itertools
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (AnswerCallbackQuery, DeleteMessage, EditMessageReplyMarkup, EditMessageText, SendChatAction,
                             SendMessage, TelegramMethod)
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update, User

from app.handlers import build_router
from app.handlers.common import UserMiddleware


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[Message] = []
        self.ids = itertools.count(1000)
        self.log: list[str] = []

    async def close(self) -> None: ...

    async def stream_content(self, *a: Any, **kw: Any):  # pragma: no cover
        yield b""

    def _message(self, chat_id: int, text: str, markup: Any, message_id: int | None = None) -> Message:
        markup = markup if isinstance(markup, InlineKeyboardMarkup) else None
        return Message(message_id=message_id or next(self.ids), date=dt.datetime.now(dt.timezone.utc),
                       chat=Chat(id=chat_id, type="private"), text=text, reply_markup=markup,
                       from_user=User(id=1, is_bot=True, first_name="bot"))

    async def make_request(self, bot: Bot, method: TelegramMethod, timeout: int | None = None) -> Any:
        if isinstance(method, SendMessage):
            msg = self._message(int(method.chat_id), method.text, method.reply_markup).as_(bot)
            self.sent.append(msg)
            self.log.append(f"BOT> {method.text}{_buttons(method.reply_markup)}")
            return msg
        if isinstance(method, EditMessageText):
            msg = self._message(int(method.chat_id), method.text, method.reply_markup, method.message_id).as_(bot)
            self.sent.append(msg)
            self.log.append(f"BOT(edit)> {method.text}{_buttons(method.reply_markup)}")
            return msg
        if isinstance(method, EditMessageReplyMarkup):
            old = next((m for m in reversed(self.sent) if m.message_id == method.message_id), None)
            msg = self._message(int(method.chat_id), old.text if old else "", method.reply_markup, method.message_id).as_(bot)
            self.sent.append(msg)
            self.log.append(f"BOT(markup)>{_buttons(method.reply_markup) or ' [кнопки убраны]'}")
            return msg
        if isinstance(method, AnswerCallbackQuery):
            if method.text:
                self.log.append(f"BOT(alert)> {method.text}")
            return True
        if isinstance(method, (DeleteMessage, SendChatAction)):
            return True
        if type(method).__name__ in ("SetMyCommands",):
            return True
        raise NotImplementedError(type(method).__name__)


def _buttons(markup: Any) -> str:
    rows = getattr(markup, "inline_keyboard", None)
    if getattr(markup, "keyboard", None):
        return "\n     (главное меню: " + ", ".join(b.text for row in markup.keyboard for b in row) + ")"
    if not rows:
        return ""
    return "\n" + "\n".join("     " + " | ".join(f"[{b.text}]" for b in row) for row in rows)


_DP: Dispatcher | None = None


def _dispatcher() -> Dispatcher:
    """Роутеры aiogram можно подключить только к одному диспетчеру, поэтому он один на весь процесс."""
    global _DP
    if _DP is None:
        _DP = Dispatcher(storage=MemoryStorage())
        _DP.update.outer_middleware(UserMiddleware())
        _DP.include_router(build_router())
    return _DP


class Sim:
    def __init__(self, db: Any, llm: Any, tg_id: int = 777000111) -> None:
        self.session = FakeSession()
        self.bot = Bot("123456:TEST", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        self.dp = _dispatcher()
        self.dp.fsm.storage = MemoryStorage()  # каждый прогон начинается с чистого состояния диалога
        self.dp["db"], self.dp["llm"] = db, llm
        self.user = User(id=tg_id, is_bot=False, first_name="Тест")
        self.chat = Chat(id=tg_id, type="private")
        self.upd = itertools.count(1)
        self.printed = 0

    async def say(self, text: str) -> None:
        self.session.log.append(f"\nUSER> {text}")
        msg = Message(message_id=next(self.upd), date=dt.datetime.now(dt.timezone.utc), chat=self.chat, from_user=self.user, text=text)
        await self.dp.feed_update(self.bot, Update(update_id=next(self.upd), message=msg))

    def find(self, label: str) -> tuple[Message, str]:
        for msg in reversed(self.session.sent):
            for row in getattr(msg.reply_markup, "inline_keyboard", None) or []:
                for button in row:
                    if label.lower() in button.text.lower() and button.callback_data:
                        return msg, button.callback_data
            # ищем только в последних сообщениях с кнопками
        raise AssertionError(f"Кнопка «{label}» не найдена")

    async def click(self, label: str) -> None:
        msg, data = self.find(label)
        self.session.log.append(f"\nUSER нажал [{label}] ({data})")
        call = CallbackQuery(id=str(next(self.upd)), from_user=self.user, chat_instance="x", message=msg, data=data)
        await self.dp.feed_update(self.bot, Update(update_id=next(self.upd), callback_query=call))

    def dump(self) -> str:
        out = "\n".join(self.session.log[self.printed:])
        self.printed = len(self.session.log)
        return out

    @property
    def last(self) -> str:
        return self.session.sent[-1].text or ""

    def texts(self, n: int = 5) -> str:
        return "\n".join(m.text or "" for m in self.session.sent[-n:])
