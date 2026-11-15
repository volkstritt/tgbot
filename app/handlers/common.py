"""Старт, главное меню, помощь, обработка ошибок и общие вспомогательные функции."""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Sequence

from aiogram import BaseMiddleware, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (CallbackQuery, ErrorEvent, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
                           Message, ReplyKeyboardMarkup, TelegramObject)

from .. import repo
from ..constants import (BTN_BUSINESS, BTN_COURSES, BTN_HELP, BTN_MATERIALS, BTN_NOTIFICATIONS, BTN_PROFILE,
                         BTN_QUESTIONS, ERROR_TEXT, HELP, MENU_BUTTONS, WELCOME, WELCOME_BACK)
from ..db import Database

log = logging.getLogger(__name__)
router = Router(name="common")

# Свободный текст внутри сценария: не команда и не кнопка главного меню (они обрабатываются своими хендлерами).
FREE_TEXT = F.text & ~F.text.startswith("/") & ~F.text.in_(set(MENU_BUTTONS))


class UserMiddleware(BaseMiddleware):
    """Перед каждым событием находит (или создаёт) пользователя по Telegram ID и кладёт его id в data."""

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = data.get("event_from_user")
        if tg_user is not None and not tg_user.is_bot:
            db: Database = data["db"]
            data["user_id"], data["is_new_user"] = await repo.ensure_user(db.store, tg_user.id)
        return await handler(event, data)


def ikb(rows: Sequence[Sequence[tuple[str, str]]]) -> InlineKeyboardMarkup:
    """Инлайн-клавиатура из строк [(текст, callback_data | https://ссылка)]."""
    keyboard = []
    for row in rows:
        buttons = []
        for text, target in row:
            if target.startswith(("http://", "https://")):
                buttons.append(InlineKeyboardButton(text=text, url=target))
            else:
                buttons.append(InlineKeyboardButton(text=text, callback_data=target))
        if buttons:
            keyboard.append(buttons)
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


MENU_ROW = [("Главное меню ❗️", "m:menu")]


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_BUSINESS)],
            [KeyboardButton(text=BTN_MATERIALS), KeyboardButton(text=BTN_COURSES)],
            [KeyboardButton(text=BTN_QUESTIONS), KeyboardButton(text=BTN_NOTIFICATIONS)],
            [KeyboardButton(text=BTN_PROFILE), KeyboardButton(text=BTN_HELP)],
        ],
        resize_keyboard=True, input_field_placeholder="Выбери раздел или напиши вопрос",
    )


def next_steps_kb() -> InlineKeyboardMarkup:
    return ikb([[("Найти полезные материалы 🔎", "m:materials")], [("Подобрать курс 🎓", "m:courses")],
                [("Задать вопрос ❓", "m:questions")], [("Мои напоминания ⏰", "m:notifications")], MENU_ROW])


async def edit_or_send(call: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> Message:
    """Обновляет сообщение с кнопками, а если это невозможно — отправляет новое."""
    message = call.message
    try:
        if isinstance(message, Message):
            result = await message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
            if isinstance(result, Message):
                return result
            return message
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc):
            return message  # type: ignore[return-value]
    return await call.bot.send_message(call.from_user.id, text, reply_markup=markup, disable_web_page_preview=True)


async def drop_keyboard(call: CallbackQuery) -> None:
    """Убирает кнопки у сообщения, чтобы повторное нажатие не выполняло действие второй раз."""
    try:
        if isinstance(call.message, Message):
            await call.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass


async def show_menu(target: Message, state: FSMContext, text: str) -> None:
    await state.clear()  # сбрасывается только текущий сценарий; профиль и напоминания остаются в БД
    await target.answer(text, reply_markup=main_menu())


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, is_new_user: bool) -> None:
    await show_menu(message, state, WELCOME if is_new_user else WELCOME_BACK)


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    await show_menu(message, state, "Главное меню. Что будем делать?")


@router.callback_query(F.data == "m:menu")
async def cb_menu(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await drop_keyboard(call)
    await show_menu(call.message, state, "Главное меню. Что будем делать?")


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message) -> None:
    await message.answer(HELP, reply_markup=main_menu())


@router.callback_query(F.data == "m:help")
async def cb_help(call: CallbackQuery) -> None:
    await call.answer()
    await call.message.answer(HELP, reply_markup=main_menu())


@router.callback_query(F.data == "m:retry")
async def cb_retry(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await drop_keyboard(call)
    await show_menu(call.message, state, "Давай попробуем ещё раз — выбери раздел или повтори сообщение.")


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery) -> None:
    await call.answer()


@router.errors()
async def on_error(event: ErrorEvent) -> bool:
    """Любая необработанная ошибка: пишем в лог и показываем пользователю понятное сообщение."""
    log.exception("Ошибка при обработке события: %r", event.exception, exc_info=event.exception)
    update = event.update
    chat_id = None
    if update.message:
        chat_id = update.message.chat.id
    elif update.callback_query:
        chat_id = update.callback_query.from_user.id
        try:
            await update.callback_query.answer()
        except Exception:  # noqa: BLE001 — ответ на callback мог уже устареть
            pass
    if chat_id is not None and update.bot is not None:
        try:
            await update.bot.send_message(
                chat_id, ERROR_TEXT,
                reply_markup=ikb([[("Повторить 🔃", "m:retry")], [("Главное меню ❗️", "m:menu")], [("Помощь ℹ️", "m:help")]]),
            )
        except Exception:  # noqa: BLE001
            log.exception("Не удалось отправить сообщение об ошибке")
    return True
