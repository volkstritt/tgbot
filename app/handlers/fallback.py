"""Свободный текст вне сценариев: определяем намерение и запускаем подходящую функцию."""
from __future__ import annotations

import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from .. import search
from ..db import Database
from ..llm import LLM
from .common import MENU_ROW, ikb, main_menu
from .materials import text_search
from .notifications import start_from_text
from .questions import handle_question

router = Router(name="fallback")

_REMINDER = re.compile(r"\b(напомни|напоминай|напомнить|напоминани[ея]|поставь напоминание)", re.I)
_GREETING = re.compile(r"^\s*(привет|здравствуй|здравствуйте|добрый (день|вечер)|доброе утро|хай|hello|hi|ку)[\s!.,)]*$", re.I)
_THANKS = re.compile(r"^\s*(спасибо|благодарю|спс|понятно|ок|окей|хорошо|ясно)[\s!.,)]*$", re.I)
_SEARCH = re.compile(r"\b(найди|найти|подбери|подобрать|покажи|посоветуй|порекомендуй|ищу|хочу (пройти|посмотреть|почитать|послушать)|"
                     r"есть ли (у вас )?(курс|стать|вебинар|подкаст|шаблон))", re.I)
_KIND_WORDS = {"course": r"\bкурс(?!\w*\s+(доллар|валют|евро|рубл))", "article": r"\bстать", "webinar": r"\bвебинар",
               "podcast": r"\bподкаст", "document": r"\bшаблон|\bобразец|\bбланк", "glossary": r"\bтермин|\bсловар",
               "calculator": r"\bкалькулятор"}


def detect_kinds(text: str) -> list[str]:
    return [kind for kind, pattern in _KIND_WORDS.items() if re.search(pattern, text, re.I)]


@router.message(F.text, ~F.text.startswith("/"))
async def any_text(message: Message, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    """Сюда попадает любой текст вне пошаговых сценариев — в том числе продолжение диалога в «Задать вопрос»."""
    text = message.text.strip()
    await state.set_state(None)
    pending = ((await state.get_data()).get("qa") or {}).get("pending")
    if pending:  # бот задал уточняющий вопрос — это ответ на него
        await handle_question(message, state, db, llm, user_id, text)
    elif _GREETING.match(text):
        await message.answer("Привет! 👋 Выбери раздел в меню или просто напиши свой вопрос о бизнесе.", reply_markup=main_menu())
    elif _THANKS.match(text):
        await message.answer("Всегда рад помочь! 🙌 Если появится вопрос — пиши.", reply_markup=main_menu())
    elif _REMINDER.search(text):
        await start_from_text(message, state, db, user_id, text)
    elif _SEARCH.search(text) and (kinds := detect_kinds(text)) or (len(text) < 60 and (kinds := detect_kinds(text)) and "?" not in text):
        # «найди курс по маркетингу», «статьи про налоги» — это поиск по каталогу
        await text_search(message, state, db, user_id, text, kinds=kinds)
    elif not (await search.make_query(db.store, text)).lexemes and len(text.split()) < 3:
        await message.answer(
            "Не совсем понял запрос 🙏 Уточни, пожалуйста, что нужно, или выбери раздел:",
            reply_markup=ikb([[("Найти полезные материалы 🔎", "m:materials")], [("Подобрать курс 🎓", "m:courses")],
                              [("Задать вопрос ❓", "m:questions")], [("Мои напоминания ⏰", "m:notifications")], MENU_ROW]),
        )
    else:
        # Всё остальное считаем вопросом к базе знаний — пользователю не нужно выбирать раздел.
        await handle_question(message, state, db, llm, user_id, text)


@router.message()
async def not_text(message: Message) -> None:
    await message.answer("Я понимаю только текстовые сообщения 🙏 Напиши вопрос текстом или выбери раздел в меню.",
                         reply_markup=main_menu())


@router.callback_query()
async def unknown_callback(call: CallbackQuery) -> None:
    await call.answer("Эта кнопка устарела — открой меню: /menu", show_alert=False)
