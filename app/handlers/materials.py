"""Поиск образовательных материалов (/materials): тема → формат → фильтр курсов → 3–5 карточек."""
from __future__ import annotations

from typing import Any, Sequence

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import repo, search
from ..constants import (BTN_MATERIALS, CATEGORIES, COURSE_FILTERS, FORMAT_ANY, FORMATS, KIND_LABEL, MATERIAL_CATEGORIES,
                         NOT_FOUND, OTHER, PRACTICAL, TOOLS, UNCLEAR_SEARCH)
from ..db import Database
from ..llm import LLM
from ..qa import profile_summary
from ..recommend import profile_keywords
from ..render import access_text, work_calendar_url, with_utm
from ..textutil import esc, llm_to_html, mask_pii, plural, truncate
from .cards import send_cards
from .common import FREE_TEXT, MENU_ROW, edit_or_send, ikb

router = Router(name="materials")
ALL_FORMATS = list(FORMATS)
PAGE = 4


class Mat(StatesGroup):
    topic = State()
    tool_query = State()


def _topics_kb(selected: Sequence[str]) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    for i, name in enumerate(MATERIAL_CATEGORIES):
        if name == OTHER:
            rows.append([("Другое ✍️", "mt:other")])
        elif name == PRACTICAL:
            rows.append([(f"🧰 {PRACTICAL}", "mt:tools")])
        else:
            rows.append([(("✅ " if name in selected else "") + name, f"mt:cat:{i}")])
    rows.append([("Готово ➡️", "mt:catdone")])
    return ikb(rows)


def _formats_kb(selected: Sequence[str]) -> InlineKeyboardMarkup:
    rows = [[(("✅ " if kind in selected else "") + label, f"mt:fmt:{kind}")] for kind, label in FORMATS.items()]
    rows += [[(FORMAT_ANY, "mt:fmt:any")], [("Готово ➡️", "mt:fmtdone")]]
    return ikb(rows)


def _empty_kb() -> InlineKeyboardMarkup:
    return ikb([[("Изменить запрос ✏️", "mt:other")], [("Выбрать другую тему 🔃", "mt:back")], MENU_ROW])


async def _ms(state: FSMContext) -> dict[str, Any]:
    return dict((await state.get_data()).get("ms") or {})


async def start_materials(message: Message, state: FSMContext, call: CallbackQuery | None = None) -> None:
    await state.set_state(Mat.topic)
    await state.update_data(ms={"cats": [], "kinds": [], "text": "", "shown": []})
    text = "Что ты хочешь найти?\nМожешь выбрать интересующую тему (одну или несколько) или написать свой вопрос."
    if call:
        await edit_or_send(call, text, _topics_kb([]))
    else:
        await message.answer(text, reply_markup=_topics_kb([]))


@router.message(Command("materials"))
@router.message(F.text == BTN_MATERIALS)
async def cmd_materials(message: Message, state: FSMContext) -> None:
    await start_materials(message, state)


@router.callback_query(F.data.in_({"m:materials", "mt:back"}))
async def cb_materials(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await start_materials(call.message, state, call=call if call.data == "m:materials" else None)


@router.callback_query(F.data.startswith("mt:cat:"))
async def cb_category(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    ms = await _ms(state)
    name = MATERIAL_CATEGORIES[int(call.data.rsplit(":", 1)[1])]
    cats = list(ms.get("cats") or [])
    cats.remove(name) if name in cats else cats.append(name)
    ms["cats"] = cats
    await state.update_data(ms=ms)
    await state.set_state(Mat.topic)
    await edit_or_send(call, "Что ты хочешь найти?\nВыбери одну или несколько тем и нажми «Готово» — или напиши свой запрос.",
                       _topics_kb(cats))


@router.callback_query(F.data == "mt:catdone")
async def cb_category_done(call: CallbackQuery, state: FSMContext) -> None:
    ms = await _ms(state)
    if not ms.get("cats") and not ms.get("text"):
        await call.answer("Выбери хотя бы одну тему или напиши запрос текстом", show_alert=True)
        return
    await call.answer()
    await _ask_format(call.message, state, call)


@router.callback_query(F.data == "mt:other")
async def cb_other(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    ms = await _ms(state)
    ms.update(text="", shown=[])
    await state.update_data(ms=ms)
    await state.set_state(Mat.topic)
    await edit_or_send(call, "Напиши своими словами, что ты ищешь 👇\nНапример: «как найти первых клиентов» или «договор аренды».")


@router.message(Mat.topic, FREE_TEXT)
async def msg_topic(message: Message, state: FSMContext, db: Database) -> None:
    text = message.text.strip()[:300]
    query = await search.make_query(db.store, text)
    ms = await _ms(state)
    ms.update(text=text, shown=[])
    await state.update_data(ms=ms)
    if not query.lexemes:  # «ну что-нибудь» — из запроса не понять, что искать
        await message.answer(UNCLEAR_SEARCH, reply_markup=_formats_kb([]))
        return
    await _ask_format(message, state)


async def _ask_format(message: Message, state: FSMContext, call: CallbackQuery | None = None) -> None:
    ms = await _ms(state)
    text = "В каком формате тебе удобнее изучать информацию?\nМожно выбрать несколько и нажать «Готово»."
    if call:
        await edit_or_send(call, text, _formats_kb(ms.get("kinds") or []))
    else:
        await message.answer(text, reply_markup=_formats_kb(ms.get("kinds") or []))


@router.callback_query(F.data.startswith("mt:fmt:"))
async def cb_format(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    ms = await _ms(state)
    kind = call.data.rsplit(":", 1)[1]
    if kind == "any":
        ms["kinds"] = []
        await state.update_data(ms=ms)
        await _after_format(call, state, db, user_id)
        return
    kinds = list(ms.get("kinds") or [])
    kinds.remove(kind) if kind in kinds else kinds.append(kind)
    ms["kinds"] = kinds
    await state.update_data(ms=ms)
    await _ask_format(call.message, state, call)


@router.callback_query(F.data == "mt:fmtdone")
async def cb_format_done(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await _after_format(call, state, db, user_id)


async def _after_format(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    ms = await _ms(state)
    if ms.get("kinds") == ["course"]:  # фильтр по условиям доступа есть только у курсов
        rows = [[(label, f"mt:cf:{key}")] for key, label in COURSE_FILTERS.items()]
        await edit_or_send(call, "Какие курсы тебе интересны?", ikb(rows))
        return
    ms["access"] = None
    await state.update_data(ms=ms)
    await edit_or_send(call, "Ищу подходящие материалы… 🔎")
    await show_results(call.message, state, db, user_id)


@router.callback_query(F.data.startswith("mt:cf:"))
async def cb_course_filter(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    ms = await _ms(state)
    key = call.data.rsplit(":", 1)[1]
    ms["access"] = None if key == "all" else key
    await state.update_data(ms=ms)
    await edit_or_send(call, f"Ищу курсы: {COURSE_FILTERS.get(key, '').lower()}… 🔎")
    await show_results(call.message, state, db, user_id)


async def show_results(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    """Запрос к каталогу с учётом темы, формата, фильтров и профиля; показ следующей порции результатов."""
    ms = await _ms(state)
    kinds = ms.get("kinds") or ALL_FORMATS
    cat_words = " ".join(CATEGORIES.get(c, c) for c in ms.get("cats") or [])
    profile = await repo.get_profile(db.store, user_id)
    boost = " ".join(x for x in (cat_words if ms.get("text") else "", profile_keywords(profile)) if x)
    query = ms.get("text") or cat_words
    shown = list(ms.get("shown") or [])
    await state.set_state(None)

    results = await search.search_materials(db.store, query, kinds=kinds, access=ms.get("access"), limit=PAGE,
                                            exclude=shown, boost_text=boost or None,
                                            min_coverage=0.5 if ms.get("text") else 0.0) if query else []
    if not results:
        if shown:
            await message.answer("Больше подходящих материалов по этому запросу нет.", reply_markup=_empty_kb())
        else:
            await message.answer(NOT_FOUND, reply_markup=_empty_kb())
        return

    label = f"по запросу «{esc(truncate(ms['text'], 80))}»" if ms.get("text") else "по теме «" + esc(", ".join(ms.get("cats") or [])) + "»"
    if not shown:
        await message.answer(f"Вот что нашлось {label}:")
    await send_cards(message, db, user_id, results, source="search")
    shown += [str(m["id"]) for m in results]
    ms["shown"] = shown
    await state.update_data(ms=ms)

    courses = [m for m in await search.get_materials(db.store, shown) if m["kind"] == "course"]
    rows = [[("Показать ещё ➕", "mt:more")]]
    if len(courses) >= 2:
        rows.append([("Сравнить курсы 🔍", "mt:compare")])
    rows += [[("Вернуться к поиску 🔎", "mt:back")], MENU_ROW]
    tail = "Хочешь сравнить найденные курсы между собой?" if len(courses) >= 2 else "Что дальше?"
    await message.answer(tail, reply_markup=ikb(rows))


@router.callback_query(F.data == "mt:more")
async def cb_more(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await call.message.edit_reply_markup(reply_markup=None)
    await show_results(call.message, state, db, user_id)


# ----------------------------------------------------------- похожие материалы
@router.callback_query(F.data.startswith("sim:"))
async def cb_similar(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    material = await search.get_material(db.store, call.data.split(":", 1)[1])
    if not material:
        await call.message.answer("Этот материал больше недоступен. Давай поищу альтернативу?",
                                  reply_markup=ikb([[("Вернуться к поиску 🔎", "mt:back")], MENU_ROW]))
        return
    similar = await search.similar_materials(db.store, material, limit=3)
    if not similar:
        await call.message.answer("Похожих материалов не нашёл 🙏", reply_markup=ikb([[("Вернуться к поиску 🔎", "mt:back")]]))
        return
    await call.message.answer(f"Похожее на «{esc(material['title'])}»:")
    await send_cards(call.message, db, user_id, similar, source="search")


# -------------------------------------------------------------- сравнение курсов
def _compare_text(courses: Sequence[dict[str, Any]]) -> str:
    blocks = []
    for i, m in enumerate(courses, 1):
        level = {"beginner": "без опыта", "advanced": "с опытом"}.get(m.get("level") or "", "не указан")
        duration = ", ".join(x for x in (m.get("duration"), plural(m["lessons"], "урок", "урока", "уроков") if m.get("lessons") else None) if x)
        lines = [
            f"<b>{i}. {esc(m['title'])}</b>",
            f"• Тема: {esc(', '.join(m.get('topics') or []) or '—')}",
            f"• Длительность: {esc(duration or '—')}",
            f"• Уровень: {level}",
            f"• Стоимость: {esc(access_text(m))}",
            f"• Сертификат: {'да' if m.get('is_certified') else 'нет'}",
        ]
        if m.get("audience"):
            lines.append(f"• Кому подойдёт: {esc(truncate(m['audience'], 150))}")
        blocks.append("\n".join(lines))
    return "🔍 <b>Сравнение курсов</b>\n\n" + "\n\n".join(blocks)


@router.callback_query(F.data == "mt:compare")
async def cb_compare(call: CallbackQuery, state: FSMContext, db: Database, llm: LLM, user_id: int) -> None:
    await call.answer()
    data = await state.get_data()
    ids = list((data.get("ms") or {}).get("shown") or []) + list(data.get("course_ids") or [])
    courses = [m for m in await search.get_materials(db.store, list(dict.fromkeys(ids))) if m["kind"] == "course"][-4:]
    if len(courses) < 2:
        await call.message.answer("Для сравнения нужно хотя бы два курса. Давай подберу ещё?",
                                  reply_markup=ikb([[("Подобрать курс 🎓", "m:courses")], MENU_ROW]))
        return
    text = _compare_text(courses)
    profile = await repo.get_profile(db.store, user_id)
    listing = "\n".join(
        f"{i}. {m['title']} | {', '.join(m.get('topics') or [])} | {m.get('duration') or '—'} | {access_text(m)} | "
        f"{truncate(m.get('description'), 200)}" for i, m in enumerate(courses, 1)
    )
    advice = await llm.complete(
        "Ты помогаешь предпринимателю выбрать между курсами платформы «Альфа-Курс». По списку курсов напиши 2–4 "
        "предложения на «ты»: кому и в какой ситуации какой курс подойдёт лучше. Используй только факты из списка, "
        "ничего не придумывай, не навязывай платные курсы. Без приветствий и списков.",
        f"Курсы:\n{listing}\n\nПрофиль бизнеса: {mask_pii(profile_summary(profile)) or 'не заполнен'}", max_tokens=350,
    )
    if advice:
        text += "\n\n💡 <b>Как выбрать:</b> " + llm_to_html(advice)
    rows = [[(f"Перейти к курсу {i} 📚", with_utm(m["url"], "search"))] for i, m in enumerate(courses, 1) if m.get("url")]
    rows += [[("Подобрать другой курс 🔃", "m:courses")], MENU_ROW]
    await call.message.answer(text, reply_markup=ikb(rows), disable_web_page_preview=True)


# ------------------------------------------------------ практические инструменты
@router.callback_query(F.data == "mt:tools")
async def cb_tools(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await state.set_state(None)
    rows = [[(label, f"mt:tool:{key}")] for key, label in TOOLS.items() if key != "calendar"]
    rows += [[(TOOLS["calendar"], with_utm(work_calendar_url(), "search"))], [("Назад ↩️", "mt:back")]]
    await edit_or_send(call, "🧰 <b>Практические инструменты</b>\nЧто нужно?", ikb(rows))


@router.callback_query(F.data.startswith("mt:tool:"))
async def cb_tool(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    kind = call.data.rsplit(":", 1)[1]
    if kind == "calculator":
        items = await search.list_materials(db.store, ["calculator"], limit=10)
        rows = [[(m["title"], with_utm(m["url"], "search"))] for m in items if m.get("url")]
        rows.append([("Назад ↩️", "mt:tools")])
        await edit_or_send(call, "🔢 <b>Калькуляторы «Альфа-Курса»</b>\nВыбери нужный — он откроется на платформе:", ikb(rows))
        await repo.log_links(db.store, user_id, items, "search")
        return
    await state.set_state(Mat.tool_query)
    await state.update_data(tool_kind=kind)
    prompt = ("📄 Какой документ нужен? Напиши название или ситуацию — например, «договор аренды» или «увольнение сотрудника»."
              if kind == "document" else "📕 Какой термин объяснить? Напиши слово — например, «EBITDA» или «кассовый разрыв».")
    await edit_or_send(call, prompt, ikb([[("Показать популярные ⭐️", f"mt:toolpop:{kind}")], [("Назад ↩️", "mt:tools")]]))


@router.callback_query(F.data.startswith("mt:toolpop:"))
async def cb_tool_popular(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    kind = call.data.rsplit(":", 1)[1]
    await state.set_state(None)
    items = await search.list_materials(db.store, [kind], limit=PAGE)
    await send_cards(call.message, db, user_id, items, source="search", back=("К инструментам 🧰", "mt:tools"))


@router.message(Mat.tool_query, FREE_TEXT)
async def msg_tool_query(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    kind = (await state.get_data()).get("tool_kind") or "document"
    items = await search.search_materials(db.store, message.text.strip()[:200], kinds=[kind], limit=PAGE, min_coverage=0.5)
    if not items:
        await message.answer(
            f"В разделе «{KIND_LABEL[kind]}» по такому запросу ничего нет 🙏 Попробуй другое слово — или поищем по всем материалам.",
            reply_markup=ikb([[("Искать по всем материалам 🔎", "mt:back")], [("К инструментам 🧰", "mt:tools")], MENU_ROW]),
        )
        return
    await send_cards(message, db, user_id, items, source="search", back=("К инструментам 🧰", "mt:tools"))
    await message.answer("Можешь написать ещё один запрос — или вернуться в меню.", reply_markup=ikb([MENU_ROW]))


async def text_search(message: Message, state: FSMContext, db: Database, user_id: int, text: str,
                      kinds: Sequence[str] | None = None) -> None:
    """Поиск по свободной фразе из главного меню («найди статьи про налоги»)."""
    await state.update_data(ms={"cats": [], "kinds": list(kinds or []), "text": text, "shown": [], "access": None})
    await show_results(message, state, db, user_id)
