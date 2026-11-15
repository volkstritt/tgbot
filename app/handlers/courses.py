"""Персональный подбор курса (/searchcourses): 4 вопроса → 3–5 курсов с объяснением выбора."""
from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from .. import repo
from ..constants import BTN_COURSES, COURSE_QUIZ, KEYWORDS, OTHER
from ..db import Database
from ..llm import LLM
from ..recommend import needs_topic, recommend_courses
from ..textutil import esc, truncate
from .cards import send_cards
from .common import FREE_TEXT, MENU_ROW, edit_or_send, ikb
from .materials import text_search

router = Router(name="courses")


class Crs(StatesGroup):
    text = State()


async def _cq(state: FSMContext) -> dict[str, Any]:
    return dict((await state.get_data()).get("cq") or {"answers": {}, "shown": []})


async def _ask(message: Message, state: FSMContext, step: int, call: CallbackQuery | None = None) -> None:
    cfg = COURSE_QUIZ[step]
    rows = [[(option + (" ✍️" if option == OTHER else ""), f"cq:{step}:{i}")] for i, option in enumerate(cfg["options"])]
    text = f"<i>Вопрос {step + 1} из {len(COURSE_QUIZ)}</i>\n{cfg['question']}"
    await state.set_state(None)
    if call:
        await edit_or_send(call, text, ikb(rows))
    else:
        await message.answer(text, reply_markup=ikb(rows))


async def start_courses(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    await state.update_data(cq={"answers": {}, "shown": []})
    profile = await repo.get_profile(db.store, user_id)
    known = "Учту то, что ты уже рассказал(а) о бизнесе. " if (profile.get("onboarding_step") or 0) else ""
    await message.answer("Давай подберём обучение под твои задачи!\n" + known +
                         "Я задам несколько вопросов, чтобы предложить наиболее подходящие варианты.")
    await _ask(message, state, 0)


@router.message(Command("searchcourses"))
@router.message(F.text == BTN_COURSES)
async def cmd_courses(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    await start_courses(message, state, db, user_id)


@router.callback_query(F.data.in_({"m:courses", "cq:again"}))
async def cb_courses(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await start_courses(call.message, state, db, user_id)


async def _next(message: Message, state: FSMContext, db: Database, llm: LLM, user_id: int, step: int,
                call: CallbackQuery | None = None) -> None:
    """Переход к следующему вопросу; после цели при необходимости уточняем тему."""
    cq = await _cq(state)
    answers = cq["answers"]
    if step == 0 and not cq.get("topic_asked"):
        profile = await repo.get_profile(db.store, user_id)
        if needs_topic(answers, profile):
            cq["topic_asked"], cq["pending"] = True, "topic"
            await state.update_data(cq=cq)
            await state.set_state(Crs.text)
            text = "Напиши коротко, какая тема или проблема тебя интересует 👇\nНапример: «налоги для ИП» или «мало заявок с сайта»."
            markup = ikb([[("Пропустить ⏭", "cq:skiptopic")]])
            if call:
                await edit_or_send(call, text, markup)
            else:
                await message.answer(text, reply_markup=markup)
            return
    if step + 1 < len(COURSE_QUIZ):
        await _ask(message, state, step + 1, call)
        return
    if call:
        await edit_or_send(call, "Подбираю курсы под твои ответы… 🎓")
    await show_recommendations(message, state, db, llm, user_id)


@router.callback_query(F.data == "cq:skiptopic")
async def cb_skip_topic(call: CallbackQuery, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    await call.answer()
    await _next(call.message, state, db, llm, user_id, 0, call)


@router.callback_query(F.data.regexp(r"^cq:\d+:\d+$"))
async def cb_quiz(call: CallbackQuery, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    await call.answer()
    _, raw_step, raw_idx = call.data.split(":")
    step, cfg = int(raw_step), COURSE_QUIZ[int(raw_step)]
    option = cfg["options"][int(raw_idx)]
    cq = await _cq(state)
    cq["answers"][cfg["key"]] = option
    if step == 0:
        cq["shown"], cq["topic_asked"] = [], False
        cq["answers"].pop("topic", None)
    if option == OTHER:
        cq["pending"], cq["pending_step"] = ("topic" if cfg["key"] == "goal" else cfg["key"]), step
        cq["topic_asked"] = True
        await state.update_data(cq=cq)
        await state.set_state(Crs.text)
        await edit_or_send(call, "Напиши своими словами 👇")
        return
    await state.update_data(cq=cq)
    await _next(call.message, state, db, llm, user_id, step, call)


@router.message(Crs.text, FREE_TEXT)
async def msg_text(message: Message, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    cq = await _cq(state)
    key = cq.pop("pending", "topic")
    step = int(cq.pop("pending_step", 0))
    cq["answers"][key] = message.text.strip()[:200]
    await state.update_data(cq=cq)
    await state.set_state(None)
    await _next(message, state, db, llm, user_id, step)


async def show_recommendations(message: Message, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    cq = await _cq(state)
    answers, shown = cq["answers"], list(cq.get("shown") or [])
    profile = await repo.get_profile(db.store, user_id)  # актуальный профиль из БД + ответы этого диалога
    await message.bot.send_chat_action(message.chat.id, "typing")
    picks, note = await recommend_courses(db.store, llm, profile, answers, exclude=shown)
    topic = answers.get("topic") or (answers.get("goal") if answers.get("goal") != OTHER else None)
    await repo.add_dialog(db.store, user_id, f"Подбор курса: {answers}", "; ".join(m["title"] for m, _ in picks), "courses")

    if not picks:
        if shown:
            await message.answer("Других подходящих курсов в каталоге нет. Могу поискать статьи, вебинары и подкасты по теме.",
                                 reply_markup=_empty_kb())
        else:
            await message.answer("По твоему запросу я не нашёл подходящих курсов 🙏\n"
                                 "Но могу предложить статьи, подкасты или вебинары по этой теме!", reply_markup=_empty_kb())
        return

    if not shown:
        head = "Я подобрал несколько вариантов, которые могут помочь тебе" + (
            f" решить задачу «{esc(truncate(topic, 80).lower())}»!" if topic else "!")
        await message.answer(head + (f"\n\n<i>{esc(note)}</i>" if note else ""))
    materials = [m for m, _ in picks]
    await send_cards(message, db, user_id, materials, source="recommendation", reasons=[r for _, r in picks], back=None)
    shown += [str(m["id"]) for m in materials]
    cq["shown"] = shown
    await state.update_data(cq=cq, course_ids=shown)

    rows = [[("Подобрать другие курсы 🔃", "cq:more")]]
    if len(shown) >= 2:
        rows.append([("Сравнить курсы 🔍", "mt:compare")])
    rows += [[("Изменить цель обучения ✏️", "cq:again")], MENU_ROW]
    await message.answer("Хочешь, напомню вернуться к выбранному курсу? Нажми «Напомнить ⏰» под его карточкой.",
                         reply_markup=ikb(rows))


def _empty_kb():
    return ikb([[("Найти статьи", "cq:alt:article"), ("Найти вебинары", "cq:alt:webinar")],
                [("Изменить запрос", "cq:again")], [("Попробовать ещё раз", "cq:retry")], MENU_ROW])


@router.callback_query(F.data.in_({"cq:more", "cq:retry"}))
async def cb_more(call: CallbackQuery, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    await call.answer()
    if call.data == "cq:retry":
        cq = await _cq(state)
        cq["shown"] = []
        await state.update_data(cq=cq)
    await call.message.edit_reply_markup(reply_markup=None)
    await show_recommendations(call.message, state, db, llm, user_id)


@router.callback_query(F.data.startswith("cq:alt:"))
async def cb_alternative(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    kind = call.data.rsplit(":", 1)[1]
    answers = (await _cq(state))["answers"]
    query = answers.get("topic") or KEYWORDS.get(answers.get("goal", ""), "") or "бизнес"
    await text_search(call.message, state, db, user_id, query, kinds=[kind, "podcast"] if kind == "webinar" else [kind])
