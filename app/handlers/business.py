"""Знакомство с пользователем (/business) и раздел «Мой профиль» (/profile)."""
from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import repo
from ..constants import (BTN_BUSINESS, BTN_PROFILE, ONBOARDING, ONBOARDING_DONE, ONBOARDING_INTRO, OTHER_LABELS)
from ..db import Database
from ..taxes import REGIME_UNKNOWN, REGIMES
from ..textutil import esc
from ..timezones import describe_tz
from .common import FREE_TEXT, MENU_ROW, edit_or_send, ikb, next_steps_kb

router = Router(name="business")


class Onb(StatesGroup):
    answer = State()
    other = State()


def _question_kb(step: int, selected: list[str], edit: bool) -> InlineKeyboardMarkup:
    cfg = ONBOARDING[step]
    rows: list[list[tuple[str, str]]] = []
    for idx, option in enumerate(cfg["options"]):
        if option in OTHER_LABELS:
            rows.append([(f"{option} ✍️", f"ob:{step}:other")])
        else:
            mark = "✅ " if cfg["multi"] and option in selected else ""
            rows.append([(mark + option, f"ob:{step}:{idx}")])
    if cfg["multi"]:
        custom = [s for s in selected if s not in cfg["options"]]
        rows += [[(f"✅ {c[:40]}", f"ob:{step}:x{i}")] for i, c in enumerate(custom)]
        rows.append([("Готово ➡️", f"ob:{step}:done")])
    rows.append([("Отмена ↩️", "pf:show")] if edit else [("Пропустить ⏭", f"ob:{step}:skip")])
    return ikb(rows)


def _question_text(step: int, edit: bool) -> str:
    head = "" if edit else f"<i>Вопрос {step + 1} из {len(ONBOARDING)}</i>\n"
    return head + ONBOARDING[step]["question"]


async def ask_step(message: Message, state: FSMContext, step: int, edit: bool = False,
                   selected: list[str] | None = None, call: CallbackQuery | None = None) -> None:
    selected = selected or []
    await state.set_state(Onb.answer)
    await state.update_data(ob={"step": step, "selected": selected, "edit": edit})
    text, markup = _question_text(step, edit), _question_kb(step, selected, edit)
    if call:
        await edit_or_send(call, text, markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _after_answer(message: Message, state: FSMContext, db: Database, user_id: int, step: int, edit: bool,
                        call: CallbackQuery | None = None) -> None:
    if edit:
        await state.set_state(None)
        await show_profile(message, db, user_id, call=call, note="Готово, обновил ✅")
        return
    if step + 1 < len(ONBOARDING):
        await ask_step(message, state, step + 1, call=call)
        return
    await state.set_state(None)
    if call:
        await edit_or_send(call, ONBOARDING_DONE, next_steps_kb())
    else:
        await message.answer(ONBOARDING_DONE, reply_markup=next_steps_kb())


async def _save(db: Database, user_id: int, step: int, value: Any, edit: bool) -> None:
    """Каждый ответ сохраняется сразу: если прервать знакомство, заполненное не пропадёт."""
    fields: dict[str, Any] = {ONBOARDING[step]["field"]: value}
    if not edit:
        profile = await repo.get_profile(db.store, user_id)
        fields["onboarding_step"] = max(profile.get("onboarding_step") or 0, step + 1)
    await repo.update_profile(db.store, user_id, **fields)


# ------------------------------------------------------------------- /business
async def start_business(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    profile = await repo.get_profile(db.store, user_id)
    step = profile.get("onboarding_step") or 0
    if step >= len(ONBOARDING):
        # Информация уже собрана — не задаём все вопросы заново.
        await state.set_state(None)
        await message.answer(
            "Ты уже рассказывал(а) мне о своём бизнесе 👍\n\n" + profile_text(profile) +
            "\n\nЕсли что-то изменилось — поправь нужный пункт.",
            reply_markup=ikb([[("Изменить ответы ✏️", "pf:show")], [("Пройти знакомство заново 🔄", "ob:restart")],
                              [("Подобрать курс 🎓", "m:courses")], MENU_ROW]),
        )
    elif step > 0:
        await message.answer("Продолжим знакомство с того места, где остановились 👇")
        await ask_step(message, state, step)
    else:
        await message.answer(ONBOARDING_INTRO)
        await ask_step(message, state, 0)


@router.message(Command("business"))
@router.message(F.text == BTN_BUSINESS)
async def cmd_business(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    await start_business(message, state, db, user_id)


@router.callback_query(F.data == "m:business")
async def cb_business(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await start_business(call.message, state, db, user_id)


@router.callback_query(F.data == "ob:restart")
async def cb_restart(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await repo.update_profile(db.store, user_id, onboarding_step=0)  # прежние ответы остаются, пока не заменены
    await ask_step(call.message, state, 0, call=call)


@router.callback_query(F.data.startswith("ob:"))
async def cb_answer(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    _, raw_step, action = call.data.split(":", 2)
    step = int(raw_step)
    data = (await state.get_data()).get("ob") or {}
    if data.get("step") != step:  # кнопка от старого сообщения: продолжаем с этого вопроса
        data = {"step": step, "selected": [], "edit": False}
    cfg, edit = ONBOARDING[step], bool(data.get("edit"))
    selected: list[str] = list(data.get("selected") or [])
    await call.answer()

    if action == "skip":
        if not edit:
            profile = await repo.get_profile(db.store, user_id)
            await repo.update_profile(db.store, user_id, onboarding_step=max(profile.get("onboarding_step") or 0, step + 1))
        await _after_answer(call.message, state, db, user_id, step, edit, call)
    elif action == "other":
        await state.set_state(Onb.other)
        await state.update_data(ob={"step": step, "selected": selected, "edit": edit})
        await edit_or_send(call, cfg["other_prompt"], ikb([[("Назад ↩️", f"ob:{step}:back")]]))
    elif action == "back":
        await ask_step(call.message, state, step, edit, selected, call)
    elif action == "done":
        await _save(db, user_id, step, selected, edit)
        await _after_answer(call.message, state, db, user_id, step, edit, call)
    elif action.startswith("x"):  # снять свой вариант, введённый текстом
        custom = [s for s in selected if s not in cfg["options"]]
        index = int(action[1:])
        if index < len(custom):
            selected.remove(custom[index])
        await ask_step(call.message, state, step, edit, selected, call)
    else:
        option = cfg["options"][int(action)]
        if cfg["multi"]:
            selected.remove(option) if option in selected else selected.append(option)
            await ask_step(call.message, state, step, edit, selected, call)
        else:
            await _save(db, user_id, step, option, edit)
            await _after_answer(call.message, state, db, user_id, step, edit, call)


@router.message(Onb.other, FREE_TEXT)
async def msg_other(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    data = (await state.get_data()).get("ob") or {}
    step, edit = int(data.get("step", 0)), bool(data.get("edit"))
    value = message.text.strip()[:200]
    if ONBOARDING[step]["multi"]:
        selected = list(data.get("selected") or [])
        if value not in selected:
            selected.append(value)
        await ask_step(message, state, step, edit, selected)
    else:
        await _save(db, user_id, step, value, edit)
        await _after_answer(message, state, db, user_id, step, edit)


def _match_option(text: str, options: list[str]) -> str | None:
    low = text.strip().lower()
    exact = [o for o in options if o.lower() == low]
    if exact:
        return exact[0]
    partial = [o for o in options if len(low) >= 4 and low in o.lower()]
    return partial[0] if len(partial) == 1 else None


@router.message(Onb.answer, FREE_TEXT)
async def msg_answer(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    """Пользователь ответил текстом вместо кнопки: пробуем сопоставить с вариантом, иначе просим уточнить."""
    data = (await state.get_data()).get("ob") or {}
    step, edit = int(data.get("step", 0)), bool(data.get("edit"))
    cfg = ONBOARDING[step]
    option = _match_option(message.text, [o for o in cfg["options"] if o not in OTHER_LABELS])
    selected = list(data.get("selected") or [])
    if option and cfg["multi"]:
        if option not in selected:
            selected.append(option)
        await ask_step(message, state, step, edit, selected)
    elif option:
        await _save(db, user_id, step, option, edit)
        await _after_answer(message, state, db, user_id, step, edit)
    else:
        await message.answer(
            "Не нашёл такого варианта среди предложенных 🙏\nВыбери подходящий кнопкой или нажми «Другое», "
            "чтобы ответить своими словами. Вопрос можно и пропустить.",
            reply_markup=_question_kb(step, selected, edit),
        )


# --------------------------------------------------------------------- профиль
def profile_text(profile: dict[str, Any]) -> str:
    def value(key: str) -> str:
        raw = profile.get(key)
        if isinstance(raw, list):
            raw = ", ".join(raw)
        return esc(raw) if raw else "<i>не указано</i>"

    lines = ["👤 <b>Мой профиль</b>"]
    lines += [f"<b>{cfg['label']}:</b> {value(cfg['field'])}" for cfg in ONBOARDING]
    lines.append(f"<b>Налоговый режим:</b> {value('tax_regime')}")
    city = esc(profile["city"]) if profile.get("city") else "<i>не указан</i>"
    lines.append(f"<b>Город:</b> {city} · часовой пояс: {esc(describe_tz(profile.get('timezone')))}")
    if profile.get("created_at"):
        lines.append(f"<i>Профиль создан {profile['created_at']:%d.%m.%Y}, обновлён {profile['updated_at']:%d.%m.%Y}</i>")
    return "\n".join(lines)


def _profile_kb() -> InlineKeyboardMarkup:
    rows = [[(f"✏️ {cfg['label']}", f"pf:edit:{i}")] for i, cfg in enumerate(ONBOARDING)]
    rows += [[("🧾 Налоговый режим", "pf:tax"), ("🏙 Город", "pf:city")],
             [("🗑 Удалить мои данные", "pf:delete")], MENU_ROW]
    return ikb(rows)


async def show_profile(message: Message, db: Database, user_id: int, call: CallbackQuery | None = None, note: str = "") -> None:
    profile = await repo.get_profile(db.store, user_id)
    text = (note + "\n\n" if note else "") + profile_text(profile)
    if not (profile.get("onboarding_step") or 0):
        text += "\n\nПрофиль пока пуст. Расскажи о бизнесе — и подборки станут точнее: /business"
    if call:
        await edit_or_send(call, text, _profile_kb())
    else:
        await message.answer(text, reply_markup=_profile_kb())


@router.message(Command("profile"))
@router.message(F.text == BTN_PROFILE)
async def cmd_profile(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    await state.set_state(None)
    await show_profile(message, db, user_id)


@router.callback_query(F.data.in_({"m:profile", "pf:show"}))
async def cb_profile(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await state.set_state(None)
    await show_profile(call.message, db, user_id, call=call if call.data == "pf:show" else None)


@router.callback_query(F.data.startswith("pf:edit:"))
async def cb_edit(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    step = int(call.data.rsplit(":", 1)[1])
    profile = await repo.get_profile(db.store, user_id)
    current = profile.get(ONBOARDING[step]["field"])
    await ask_step(call.message, state, step, edit=True, selected=list(current) if isinstance(current, list) else [], call=call)


@router.callback_query(F.data == "pf:tax")
async def cb_tax(call: CallbackQuery) -> None:
    await call.answer()
    rows = [[(label, f"pft:{code}")] for code, label in REGIMES.items()]
    rows += [[(REGIME_UNKNOWN, "pft:none")], [("Отмена ↩️", "pf:show")]]
    await edit_or_send(call, "Какой у тебя налоговый режим? Он нужен для напоминаний о сроках уплаты налогов.", ikb(rows))


@router.callback_query(F.data.startswith("pft:"))
async def cb_tax_set(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    code = call.data.split(":", 1)[1]
    await repo.update_profile(db.store, user_id, tax_regime=REGIMES.get(code))
    await show_profile(call.message, db, user_id, call=call, note="Готово, обновил ✅")


@router.callback_query(F.data == "pf:delete")
async def cb_delete(call: CallbackQuery) -> None:
    await call.answer()
    await edit_or_send(
        call, "Удалить профиль, историю диалогов и все напоминания? Это действие нельзя отменить.",
        ikb([[("Да, удалить всё", "pf:delete_yes")], [("Оставить", "pf:show")]]),
    )


@router.callback_query(F.data == "pf:delete_yes")
async def cb_delete_yes(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await repo.delete_user(db.store, user_id)
    await state.clear()
    await edit_or_send(call, "Готово, все твои данные удалены. Чтобы начать заново, отправь /start.")
