"""Консультация по базе знаний (/questions): ответ, уточнение, честное «не знаю», оценка ответа."""
from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import qa, repo, search
from ..constants import (BTN_QUESTIONS, CLARIFY_OPTIONS, FEEDBACK_REASONS, OTHER, QA_CLARIFY, QA_INTRO, QA_NO_ANSWER,
                         QA_PARTIAL)
from ..db import Database
from ..llm import LLM
from ..render import linked_line
from ..textutil import truncate
from .common import FREE_TEXT, MENU_ROW, drop_keyboard, ikb
from .materials import text_search

router = Router(name="questions")


class QA(StatesGroup):
    chat = State()
    comment = State()


def _answer_kb() -> InlineKeyboardMarkup:
    return ikb([[("Да, спасибо! 👍", "qa:ok"), ("Не помогло 👎", "qa:bad")],
                [("Объясни подробнее", "qa:detail"), ("Приведи пример", "qa:example")],
                [("Найди материалы по теме 🔎", "qa:mats")], [("Задать другой вопрос 💬", "qa:new")]])


def _no_answer_kb() -> InlineKeyboardMarkup:
    return ikb([[("Поиск похожих материалов 🔎", "qa:mats")], [("Переформулировать вопрос ✏️", "qa:rephrase")],
                [("Задать другой вопрос 💬", "qa:new")]])


async def _qa(state: FSMContext) -> dict[str, Any]:
    return dict((await state.get_data()).get("qa") or {"history": []})


async def start_questions(message: Message, state: FSMContext) -> None:
    await state.set_state(QA.chat)
    await state.update_data(qa={"history": []})
    await message.answer(QA_INTRO)


@router.message(Command("questions"))
@router.message(F.text == BTN_QUESTIONS)
async def cmd_questions(message: Message, state: FSMContext) -> None:
    await start_questions(message, state)


@router.callback_query(F.data == "m:questions")
async def cb_questions(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await start_questions(call.message, state)


def _body(ans: qa.Answer) -> str:
    """Текст ответа + ссылки на материалы-источники + подходящий курс (если есть)."""
    text = ans.text
    if ans.sources:
        text += "\n\n📚 <b>Материалы «Альфа-Курса» по теме:</b>\n" + "\n".join(linked_line(m, "consultation") for m in ans.sources)
    if ans.suggestion:
        text += "\n\n💡 Чтобы разобраться глубже:\n" + linked_line(ans.suggestion, "consultation")
    return text


async def handle_question(message: Message, state: FSMContext, db: Database, llm: LLM, user_id: int, text: str,
                          mode: str | None = None) -> None:
    """Общий обработчик вопроса: и из раздела «Задать вопрос», и из свободного текста в меню."""
    data = await _qa(state)
    question = text.strip()[:1000]
    pending = data.pop("pending", None)
    if pending and not mode:
        question = f"{pending} {question}"  # ответ на уточняющий вопрос дополняет исходный
    await state.set_state(QA.chat)

    if not mode and not pending and await qa.is_vague(db.store, question):
        data["pending"] = question
        await state.update_data(qa=data)
        rows = [[(o + (" ✍️" if o == OTHER else ""), f"qa:cl:{i}")] for i, o in enumerate(CLARIFY_OPTIONS)]
        await message.answer(QA_CLARIFY, reply_markup=ikb(rows))
        return

    wait = await message.answer("Ищу ответ в базе знаний «Альфа-Курса»… 🔎")
    await message.bot.send_chat_action(message.chat.id, "typing")
    profile = await repo.get_profile(db.store, user_id)  # актуальный профиль для персонализации
    history = [tuple(pair) for pair in data.get("history") or []]
    ans = await qa.answer(db.store, llm, question, profile=profile, history=history, mode=mode,
                          search_text=data.get("search_text") if mode else None)
    try:
        await wait.delete()
    except Exception:  # noqa: BLE001 — сообщение-заглушку могли удалить
        pass

    data.update(last_q=question, search_text=ans.search_text)
    if ans.status == "clarify":
        data["pending"] = question
        await state.update_data(qa=data)
        await message.answer(ans.text + "\n\n<i>Ответь сообщением — и я уточню ответ.</i>",
                             reply_markup=ikb([[("Задать другой вопрос 💬", "qa:new")]]))
        return

    if ans.status == "no_answer":
        data["dialog_id"] = await repo.add_dialog(db.store, user_id, question, "[в базе знаний нет ответа]")
        await state.update_data(qa=data)
        await message.answer(QA_NO_ANSWER, reply_markup=_no_answer_kb())
        return

    body = _body(ans)
    data["dialog_id"] = await repo.add_dialog(db.store, user_id, question, ans.plain)
    data["history"] = [*history, (question, truncate(ans.plain, 600))][-3:]
    await repo.log_links(db.store, user_id, [*ans.sources, *([ans.suggestion] if ans.suggestion else [])], "consultation")
    if ans.status == "partial":
        data["partial"] = body
        await state.update_data(qa=data)
        await message.answer(QA_PARTIAL, reply_markup=ikb(
            [[("Показать найденную информацию", "qa:show")], [("Найти дополнительные материалы 🔎", "qa:mats")],
             [("Переформулировать вопрос ✏️", "qa:rephrase")], [("Задать другой вопрос 💬", "qa:new")]]))
        return
    await state.update_data(qa=data)
    await message.answer(body, disable_web_page_preview=True)
    await message.answer("Удалось разобраться?", reply_markup=_answer_kb())


@router.callback_query(F.data == "qa:show")
async def cb_show_partial(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    data = await _qa(state)
    await drop_keyboard(call)
    await call.message.answer(data.get("partial") or "Этот ответ уже недоступен — задай вопрос ещё раз.",
                              disable_web_page_preview=True)
    await call.message.answer("Удалось разобраться?", reply_markup=_answer_kb())


@router.callback_query(F.data.startswith("qa:cl:"))
async def cb_clarify(call: CallbackQuery, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    await call.answer()
    option = CLARIFY_OPTIONS[int(call.data.rsplit(":", 1)[1])]
    await drop_keyboard(call)
    if option == OTHER:
        await state.set_state(QA.chat)
        await call.message.answer("Напиши, о чём именно речь 👇")
        return
    await handle_question(call.message, state, db, llm, user_id, option)


@router.callback_query(F.data.in_({"qa:detail", "qa:example"}))
async def cb_followup(call: CallbackQuery, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    await call.answer()
    data = await _qa(state)
    if not data.get("last_q"):
        await call.message.answer("Напиши вопрос — и я постараюсь помочь.")
        return
    await drop_keyboard(call)
    await handle_question(call.message, state, db, llm, user_id, data["last_q"], mode=call.data.split(":")[1])


@router.callback_query(F.data == "qa:mats")
async def cb_materials(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    data = await _qa(state)
    query = data.get("search_text") or data.get("last_q")
    if not query:
        await call.message.answer("Напиши тему — и я поищу материалы.")
        return
    lexemes = (await search.make_query(db.store, query)).lexemes
    if not lexemes:
        await call.message.answer("По такой формулировке сложно искать. Попробуй описать тему другими словами.")
        return
    await text_search(call.message, state, db, user_id, query)


@router.callback_query(F.data.in_({"qa:new", "qa:rephrase", "qa:cont"}))
async def cb_new(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    data = await _qa(state)
    data.pop("pending", None)
    if call.data == "qa:new":
        data["history"] = []  # новая тема — прошлый контекст не нужен
    await state.update_data(qa=data)
    await state.set_state(QA.chat)
    await drop_keyboard(call)
    await call.message.answer({"qa:new": "Напиши новый вопрос 👇", "qa:rephrase": "Попробуй сформулировать вопрос иначе 👇",
                               "qa:cont": "Продолжаем — задавай следующий вопрос 👇"}[call.data])


# ------------------------------------------------------------------ оценка ответа
@router.callback_query(F.data == "qa:ok")
async def cb_helpful(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer("Спасибо за оценку!")
    data = await _qa(state)
    if data.get("dialog_id"):
        await repo.add_feedback(db.store, user_id, data["dialog_id"], 1)
    await drop_keyboard(call)
    await call.message.answer(
        "Рад помочь! 🙌 Чтобы лучше разобраться в теме, могу предложить материалы «Альфа-Курса».",
        reply_markup=ikb([[("Найти полезные материалы 🔎", "qa:mats")], [("Подобрать курс 🎓", "m:courses")],
                          [("Напомнить вернуться к теме ⏰", "rq:topic")], [("Продолжить диалог 💬", "qa:cont")]]),
    )


@router.callback_query(F.data == "qa:bad")
async def cb_not_helpful(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    data = await _qa(state)
    if data.get("dialog_id"):
        await repo.add_feedback(db.store, user_id, data["dialog_id"], -1)
    await drop_keyboard(call)
    rows = [[(reason, f"qa:reason:{i}")] for i, reason in enumerate(FEEDBACK_REASONS)]
    await call.message.answer("Жаль 😔 Подскажи, что именно было не так?", reply_markup=ikb(rows))


async def _after_bad(message: Message) -> None:
    await message.answer(
        "Спасибо, учту! Попробуй переформулировать вопрос — или поищем материалы по теме.",
        reply_markup=ikb([[("Переформулировать вопрос ✏️", "qa:rephrase")], [("Найди материалы по теме 🔎", "qa:mats")], MENU_ROW]),
    )


@router.callback_query(F.data.startswith("qa:reason:"))
async def cb_reason(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    reason = FEEDBACK_REASONS[int(call.data.rsplit(":", 1)[1])]
    await drop_keyboard(call)
    if reason == OTHER:
        await state.set_state(QA.comment)
        await call.message.answer("Напиши коротко, что было не так 👇")
        return
    data = await _qa(state)
    if data.get("dialog_id"):
        await repo.add_feedback(db.store, user_id, data["dialog_id"], -1, reason)
    await _after_bad(call.message)


@router.message(QA.comment, FREE_TEXT)
async def msg_comment(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    data = await _qa(state)
    if data.get("dialog_id"):
        await repo.add_feedback(db.store, user_id, data["dialog_id"], -1, message.text.strip()[:500])
    await state.set_state(QA.chat)
    await _after_bad(message)
