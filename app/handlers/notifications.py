"""Напоминания (/notifications): создание, список, изменение частоты, отключение, налоговые сроки, часовой пояс."""
from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import repo, schedule, search, taxes
from ..config import settings
from ..constants import BTN_NOTIFICATIONS, REMINDER_CATEGORIES, REMINDER_INTRO, REPEAT_CHOICES, STATUS_LABELS, TIME_CHOICES
from ..db import Database
from ..render import with_utm
from ..textutil import esc, truncate
from ..timezones import describe_tz, format_offset, get_tz, resolve_timezone
from .business import show_profile
from .common import FREE_TEXT, MENU_ROW, drop_keyboard, edit_or_send, ikb

router = Router(name="notifications")
MONTH_NAMES = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")
NEEDS_DATE = ("once", "weekly", "monthly", "custom", "yearly")


class Rem(StatesGroup):
    city = State()
    title = State()
    interval = State()
    date = State()
    time = State()
    search = State()


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _tz(db: Database, user_id: int):
    profile = await repo.get_profile(db.store, user_id)
    return profile.get("timezone"), get_tz(profile.get("timezone"), settings.default_timezone)


async def _draft(state: FSMContext) -> dict[str, Any]:
    return dict((await state.get_data()).get("rem") or {})


async def _say(message: Message, call: CallbackQuery | None, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    if call:
        await edit_or_send(call, text, markup)
    else:
        await message.answer(text, reply_markup=markup, disable_web_page_preview=True)


# ------------------------------------------------------------------------- меню
async def _menu_kb(db: Database, user_id: int) -> InlineKeyboardMarkup:
    user = await repo.get_user(db.store, user_id)
    toggle = ("Отключить напоминания ⛔️", "rn:off") if user and user["notifications_enabled"] else ("Включить напоминания 🔔", "rn:on")
    return ikb([[("Создать напоминание ⏰", "rn:new")], [("Мои активные напоминания 📋", "rn:list")],
                [("Налоговые сроки 🧾", "rn:tax")], [("Настроить частоту 🕒", "rn:freq")], [toggle], MENU_ROW])


async def show_menu(message: Message, state: FSMContext, db: Database, user_id: int, call: CallbackQuery | None = None,
                    note: str = "") -> None:
    await state.set_state(None)
    await state.update_data(rem=None)
    user = await repo.get_user(db.store, user_id)
    text = (note + "\n\n" if note else "") + REMINDER_INTRO
    if user and not user["notifications_enabled"]:
        text += "\n\n⛔️ Сейчас все напоминания отключены — я ничего не присылаю."
    await _say(message, call, text, await _menu_kb(db, user_id))


@router.message(Command("notifications"))
@router.message(F.text == BTN_NOTIFICATIONS)
async def cmd_notifications(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    await show_menu(message, state, db, user_id)


@router.callback_query(F.data.in_({"m:notifications", "rn:menu"}))
async def cb_menu(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await show_menu(call.message, state, db, user_id, call=call if call.data == "rn:menu" else None)


# ------------------------------------------------------------ мастер напоминания
def _calendar_kb(year: int, month: int, today: date) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = [
        [("Сегодня", f"rn:date:{today.isoformat()}"), ("Завтра", f"rn:date:{(today + timedelta(days=1)).isoformat()}"),
         ("Через неделю", f"rn:date:{(today + timedelta(days=7)).isoformat()}")],
        [(f"{MONTH_NAMES[month - 1]} {year}", "noop")],
        [(d, "noop") for d in ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")],
    ]
    for week in calendar.monthcalendar(year, month):
        row = []
        for day in week:
            current = date(year, month, day) if day else None
            row.append((str(day), f"rn:date:{current.isoformat()}") if current and current >= today else (" ", "noop"))
        rows.append(row)
    prev_month = (date(year, month, 1) - timedelta(days=1)).replace(day=1)
    next_month = (date(year, month, 28) + timedelta(days=7)).replace(day=1)
    nav = [("◀️", f"rn:cal:{prev_month:%Y-%m}")] if prev_month >= today.replace(day=1) else [(" ", "noop")]
    rows.append(nav + [("Отменить 🚫", "rn:cancel"), ("▶️", f"rn:cal:{next_month:%Y-%m}")])
    return ikb(rows)


_DELIVERY_NOTE = (
    "\n\nСообщение придёт при ближайшей проверке напоминаний, не обязательно в указанную минуту."
)


def _summary(draft: dict[str, Any], first: datetime, tz) -> str:
    local = first.astimezone(tz)
    if draft["repeat"] == "once":
        return (f"Проверим напоминание:\n<b>Событие:</b> {esc(draft['title'])}\n<b>Дата:</b> {local:%d.%m.%Y}\n"
                f"<b>Время:</b> {local:%H:%M}\n\nВсё верно?{_DELIVERY_NOTE}")
    return (f"Проверим:\n<b>Событие:</b> {esc(draft['title'])}\n"
            f"<b>Частота:</b> {schedule.repeat_label(draft['repeat'], draft.get('interval'))}\n"
            f"<b>Время:</b> {local:%H:%M}\n<b>Ближайшее напоминание:</b> {schedule.format_local(first, tz)}\n\n"
            + ("Подтвердить изменения?" if draft.get("id") else "Подтвердить создание?")
            + _DELIVERY_NOTE)


async def proceed(message: Message, state: FSMContext, db: Database, user_id: int, call: CallbackQuery | None = None) -> None:
    """Спрашивает следующее недостающее поле напоминания; когда всё есть — показывает итог на подтверждение."""
    draft = await _draft(state)
    tz_name, tz = await _tz(db, user_id)
    today = _now().astimezone(tz).date()

    if not tz_name:  # без часового пояса нельзя правильно рассчитать время отправки
        await state.set_state(Rem.city)
        await state.update_data(tz_return="reminder")
        await _say(message, call, "Укажи свой город, чтобы я мог правильно определить время отправки напоминаний 🏙")
        return
    if not draft.get("title"):
        if not draft.get("category") and not draft.get("id"):
            rows = [[(c, f"rn:cat:{i}")] for i, c in enumerate(REMINDER_CATEGORIES)] + [[("Отменить 🚫", "rn:cancel")]]
            await state.set_state(None)
            await _say(message, call, "О чём тебе нужно напомнить?", ikb(rows))
            return
        await state.set_state(Rem.title)
        await _say(message, call, "Напиши, о чём именно нужно напомнить и я напомню!", ikb([[("Отменить 🚫", "rn:cancel")]]))
        return
    if not draft.get("repeat"):
        rows = [[(label, f"rn:rep:{code}")] for code, label in REPEAT_CHOICES] + [[("Отменить 🚫", "rn:cancel")]]
        await state.set_state(None)
        await _say(message, call, f"«{esc(draft['title'])}»\n\nКак часто напоминать тебе об этом?", ikb(rows))
        return
    if draft["repeat"] == "custom" and not draft.get("interval"):
        await state.set_state(Rem.interval)
        await _say(message, call, "Раз в сколько дней напоминать? Напиши число, например 3.", ikb([[("Отменить 🚫", "rn:cancel")]]))
        return
    if draft["repeat"] in NEEDS_DATE and not draft.get("date"):
        prompt = {"once": "Когда напомнить?", "weekly": "С какого дня начать? Дальше буду напоминать в этот же день недели.",
                  "monthly": "С какого дня начать? Дальше буду напоминать в это же число каждого месяца.",
                  "yearly": "В какой день напоминать каждый год?"}.get(draft["repeat"], "С какого дня начать?")
        await state.set_state(Rem.date)
        await _say(message, call, prompt + "\nВыбери дату в календаре или напиши её, например «25.12» или «завтра».",
                   _calendar_kb(today.year, today.month, today))
        return
    if not draft.get("time"):
        rows = [[(t, f"rn:time:{t.replace(':', '')}") for t in TIME_CHOICES[i:i + 4]] for i in range(0, len(TIME_CHOICES), 4)]
        rows.append([("Отменить 🚫", "rn:cancel")])
        await state.set_state(Rem.time)
        question = "В какое время тебе удобно получить напоминание?" if draft["repeat"] == "once" else "В какое время отправлять напоминания?"
        await _say(message, call, question + "\nВыбери вариант или напиши своё время, например 09:30.", ikb(rows))
        return

    start_day = date.fromisoformat(draft["date"]) if draft.get("date") else today
    at = time.fromisoformat(draft["time"])
    first = schedule.first_occurrence(draft["repeat"], draft.get("interval"), start_day, at, tz, _now())
    if draft["repeat"] == "once" and first <= _now():
        draft.pop("date", None), draft.pop("time", None)
        await state.update_data(rem=draft)
        await state.set_state(Rem.date)
        await _say(message, call, "Это время уже прошло 🙏 Выбери дату и время в будущем.",
                   _calendar_kb(today.year, today.month, today))
        return
    draft["first"] = first.isoformat()
    await state.update_data(rem=draft)
    await state.set_state(None)
    if draft["repeat"] == "once":
        rows = [[("Подтвердить ✅", "rn:ok")], [("Изменить дату 📅", "rn:ch:date"), ("Изменить время 🕒", "rn:ch:time")],
                [("Отменить 🚫", "rn:cancel")]]
    else:
        rows = [[("Подтвердить ✅", "rn:ok")], [("Изменить ✏️", "rn:change")], [("Отменить 🚫", "rn:cancel")]]
    await _say(message, call, _summary(draft, first, tz), ikb(rows))


@router.callback_query(F.data == "rn:new")
async def cb_new(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await state.update_data(rem={})
    await proceed(call.message, state, db, user_id, call)


@router.callback_query(F.data.startswith("rn:cat:"))
async def cb_category(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    draft = await _draft(state)
    draft["category"] = REMINDER_CATEGORIES[int(call.data.rsplit(":", 1)[1])]
    await state.update_data(rem=draft)
    await proceed(call.message, state, db, user_id, call)


@router.message(Rem.title, FREE_TEXT)
async def msg_title(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    draft = await _draft(state)
    text = message.text.strip()
    draft["title"] = (schedule.extract_title(text) or text)[:200]
    draft.setdefault("category", "Другое")
    await state.update_data(rem=draft)
    await proceed(message, state, db, user_id)


@router.callback_query(F.data.startswith("rn:rep:"))
async def cb_repeat(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    draft = await _draft(state)
    if not draft.get("title"):
        await show_menu(call.message, state, db, user_id, call, "Это напоминание уже создано или отменено.")
        return
    draft["repeat"] = call.data.rsplit(":", 1)[1]
    draft.pop("interval", None)
    await state.update_data(rem=draft)
    await proceed(call.message, state, db, user_id, call)


@router.message(Rem.interval, FREE_TEXT)
async def msg_interval(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    digits = "".join(ch for ch in message.text if ch.isdigit())
    if not digits or not 1 <= int(digits) <= 365:
        await message.answer("Напиши число дней от 1 до 365, например 3.")
        return
    draft = await _draft(state)
    draft["interval"] = int(digits)
    await state.update_data(rem=draft)
    await proceed(message, state, db, user_id)


@router.callback_query(F.data.startswith("rn:cal:"))
async def cb_calendar(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    year, month = map(int, call.data.rsplit(":", 1)[1].split("-"))
    _, tz = await _tz(db, user_id)
    await call.message.edit_reply_markup(reply_markup=_calendar_kb(year, month, _now().astimezone(tz).date()))


@router.callback_query(F.data.startswith("rn:date:"))
async def cb_date(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    draft = await _draft(state)
    if not draft.get("title"):
        await show_menu(call.message, state, db, user_id, call, "Это напоминание уже создано или отменено.")
        return
    draft["date"] = call.data.split(":", 2)[2]
    await state.update_data(rem=draft)
    await proceed(call.message, state, db, user_id, call)


@router.message(Rem.date, FREE_TEXT)
async def msg_date(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    _, tz = await _tz(db, user_id)
    today = _now().astimezone(tz).date()
    parsed = schedule.parse_date(message.text, today)
    if parsed is None or parsed < today:
        text = "Эта дата уже прошла 🙏" if parsed else "Не получилось распознать дату 🙏"
        await message.answer(text + " Выбери её в календаре:", reply_markup=_calendar_kb(today.year, today.month, today))
        return
    draft = await _draft(state)
    draft["date"] = parsed.isoformat()
    if (at := schedule.parse_time(message.text)) and not draft.get("time"):
        draft["time"] = at.strftime("%H:%M")
    await state.update_data(rem=draft)
    await proceed(message, state, db, user_id)


@router.callback_query(F.data.startswith("rn:time:"))
async def cb_time(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    draft = await _draft(state)
    if not draft.get("title"):
        await show_menu(call.message, state, db, user_id, call, "Это напоминание уже создано или отменено.")
        return
    raw = call.data.rsplit(":", 1)[1]
    draft["time"] = f"{raw[:2]}:{raw[2:]}"
    await state.update_data(rem=draft)
    await proceed(call.message, state, db, user_id, call)


@router.message(Rem.time, FREE_TEXT)
async def msg_time(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    parsed = schedule.parse_time(message.text)
    if parsed is None:
        await message.answer("Не понял время 🙏 Напиши в формате ЧЧ:ММ, например 09:30.")
        return
    draft = await _draft(state)
    draft["time"] = parsed.strftime("%H:%M")
    await state.update_data(rem=draft)
    await proceed(message, state, db, user_id)


@router.callback_query(F.data == "rn:change")
async def cb_change(call: CallbackQuery) -> None:
    await call.answer()
    await edit_or_send(call, "Что изменить?", ikb([[("Название события", "rn:ch:title")], [("Частоту напоминания", "rn:ch:repeat")],
                                                 [("Время напоминания", "rn:ch:time")], [("Отменить 🚫", "rn:cancel")]]))


@router.callback_query(F.data.startswith("rn:ch:"))
async def cb_change_field(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    draft = await _draft(state)
    if not draft:
        await show_menu(call.message, state, db, user_id, call, "Это напоминание уже создано или отменено.")
        return
    field = call.data.rsplit(":", 1)[1]
    draft.pop(field, None)
    if field == "repeat":
        draft.pop("interval", None), draft.pop("date", None)
    await state.update_data(rem=draft)
    await proceed(call.message, state, db, user_id, call)


@router.callback_query(F.data == "rn:cancel")
async def cb_cancel(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await show_menu(call.message, state, db, user_id, call, "Отменил, напоминание не создано.")


@router.callback_query(F.data == "rn:ok")
async def cb_confirm(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    draft = await _draft(state)
    if not draft.get("first") or not draft.get("title"):
        # Повторное нажатие «Подтвердить»: черновик уже сохранён — дубликат не создаём.
        await call.answer("Это напоминание уже сохранено ✅")
        await drop_keyboard(call)
        return
    await call.answer()
    await state.update_data(rem=None)
    first = datetime.fromisoformat(draft["first"])
    if draft.get("id"):
        await repo.update_notification(db.store, user_id, int(draft["id"]), title=draft["title"], notification_datetime=first,
                                       next_notification_datetime=first, repeat_type=draft["repeat"],
                                       repeat_interval=draft.get("interval"), status="active")
    else:
        await repo.create_notification(db.store, user_id, draft["title"], first, draft["repeat"], draft.get("interval"),
                                       draft.get("category"), draft.get("url"))
    _, tz = await _tz(db, user_id)
    done = "Готово! Я напомню тебе в выбранное время! ✅" if draft["repeat"] == "once" else "Готово! Я буду напоминать тебе в выбранное время! ✅"
    text = f"{done}\n\n<b>{esc(draft['title'])}</b>\nБлижайшее напоминание: {schedule.format_local(first, tz)}"
    user = await repo.get_user(db.store, user_id)
    rows = [[("Мои активные напоминания 📋", "rn:list")], [("Создать ещё ⏰", "rn:new")], MENU_ROW]
    if user and not user["notifications_enabled"]:
        text += "\n\n⚠️ Сейчас напоминания отключены. Включи их, чтобы получить это сообщение."
        rows.insert(0, [("Включить напоминания 🔔", "rn:on")])
    await edit_or_send(call, text, ikb(rows))


# --------------------------------------------- быстрый старт из других сценариев
async def start_draft(message: Message, state: FSMContext, db: Database, user_id: int, draft: dict[str, Any]) -> None:
    await state.update_data(rem=draft)
    await proceed(message, state, db, user_id)


async def start_from_text(message: Message, state: FSMContext, db: Database, user_id: int, text: str) -> None:
    """«Напомни завтра в 10 оплатить налог» → черновик с уже распознанными названием, датой и временем."""
    _, tz = await _tz(db, user_id)
    now_local = _now().astimezone(tz)
    draft: dict[str, Any] = {"category": "Другое"}
    if title := schedule.extract_title(text):
        draft["title"] = title[:200]
    relative = schedule.parse_relative(text, now_local)
    parsed_date, parsed_time = schedule.parse_date(text, now_local.date()), schedule.parse_time(text)
    if relative:
        draft.update(date=relative.date().isoformat(), time=relative.strftime("%H:%M"), repeat="once")
    else:
        if parsed_date and parsed_date >= now_local.date():
            draft["date"] = parsed_date.isoformat()
        if parsed_time:
            draft["time"] = parsed_time.strftime("%H:%M")
        if repeat := schedule.guess_repeat(text):
            draft["repeat"] = repeat
        elif parsed_date:
            draft["repeat"] = "once"
    await start_draft(message, state, db, user_id, draft)


@router.callback_query(F.data.startswith("rm:"))
async def cb_remind_material(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    material = await search.get_material(db.store, call.data.split(":", 1)[1])
    if not material:
        await call.message.answer("Этот материал больше недоступен 🙏")
        return
    await call.message.answer("Хорошо, напомню вернуться к этому материалу ⏰")
    await start_draft(call.message, state, db, user_id, {
        "title": f"Изучить: {truncate(material['title'], 150)}", "category": "Изучить определённый материал",
        "url": material.get("url"), "repeat": "once"})


@router.callback_query(F.data == "rq:topic")
async def cb_remind_topic(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    question = ((await state.get_data()).get("qa") or {}).get("last_q") or "интересной теме"
    await start_draft(call.message, state, db, user_id, {
        "title": f"Вернуться к теме: {truncate(question, 150)}", "category": "Продолжить обучение", "repeat": "once"})


# ------------------------------------------------------------- список напоминаний
def _item_text(n: Any, tz) -> str:
    when = schedule.format_local(n["next_notification_datetime"], tz) if n["status"] == "active" else "—"
    return (f"<b>{esc(n['title'])}</b>\nБлижайшее: {when}\n"
            f"Частота: {schedule.repeat_label(n['repeat_type'], n['repeat_interval'])}\n"
            f"Статус: {STATUS_LABELS.get(n['status'], n['status'])}")


def _item_kb(n: Any) -> InlineKeyboardMarkup:
    toggle = ("Отключить ⛔️", f"ri:pause:{n['id']}") if n["status"] == "active" else ("Включить ▶️", f"ri:resume:{n['id']}")
    return ikb([[("Изменить ✏️", f"ri:edit:{n['id']}"), ("Изменить частоту 🕒", f"ri:freq:{n['id']}")],
                [toggle, ("Удалить 🚫", f"ri:del:{n['id']}")]])


@router.callback_query(F.data == "rn:list")
async def cb_list(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await state.set_state(None)
    items = await repo.list_notifications(db.store, user_id)
    if not items:
        await edit_or_send(call, "У тебя пока нет активных напоминаний!\nХочешь создать первое?",
                           ikb([[("Создать напоминание ⏰", "rn:new")], MENU_ROW]))
        return
    _, tz = await _tz(db, user_id)
    await call.message.answer(f"📋 <b>Твои напоминания</b> ({len(items)}):")
    for n in items[:15]:
        await call.message.answer(_item_text(n, tz), reply_markup=_item_kb(n))
    await call.message.answer("Что дальше?", reply_markup=ikb([[("Создать напоминание ⏰", "rn:new")], [("К напоминаниям ↩️", "rn:menu")], MENU_ROW]))


async def _load(call: CallbackQuery, db: Database, user_id: int) -> Any | None:
    """Напоминание по id из callback_data; если его уже нет — сообщаем об этом."""
    notification = await repo.get_notification(db.store, user_id, int(call.data.split(":")[2]))
    if notification is None:
        await call.answer("Такого напоминания уже нет", show_alert=True)
        await drop_keyboard(call)
    return notification


def _to_draft(n: Any, tz) -> dict[str, Any]:
    local = (n["next_notification_datetime"] or n["notification_datetime"]).astimezone(tz)
    return {"id": n["id"], "title": n["title"], "repeat": n["repeat_type"], "interval": n["repeat_interval"],
            "date": local.date().isoformat(), "time": local.strftime("%H:%M"), "category": n["category"]}


@router.callback_query(F.data.startswith("ri:edit:"))
async def cb_item_edit(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    await edit_or_send(call, f"<b>{esc(n['title'])}</b>\nЧто изменить?", ikb(
        [[("Название", f"ri:e:{n['id']}:title")], [("Дату 📅", f"ri:e:{n['id']}:date"), ("Время 🕒", f"ri:e:{n['id']}:time")],
         [("Назад ↩️", "rn:list")]]))


@router.callback_query(F.data.startswith("ri:e:"))
async def cb_item_edit_field(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    _, tz = await _tz(db, user_id)
    draft = _to_draft(n, tz)
    draft.pop(call.data.split(":")[3], None)
    await state.update_data(rem=draft)
    await proceed(call.message, state, db, user_id, call)


@router.callback_query(F.data.startswith("ri:freq:"))
async def cb_item_freq(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    _, tz = await _tz(db, user_id)
    draft = _to_draft(n, tz)
    current = schedule.repeat_label(draft.pop("repeat"), draft.pop("interval", None))
    await state.update_data(rem=draft)
    await call.message.answer(f"Сейчас частота напоминания «{esc(n['title'])}» — {current}.")
    await proceed(call.message, state, db, user_id)


@router.callback_query(F.data.startswith("ri:pause:"))
async def cb_item_pause(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    await edit_or_send(call, f"<b>{esc(n['title'])}</b>\n\nТы действительно хочешь отключить это напоминание?",
                       ikb([[("Да, отключить!", f"ri:pauseyes:{n['id']}")], [("Оставить!", "rn:list")]]))


@router.callback_query(F.data.startswith("ri:pauseyes:"))
async def cb_item_pause_yes(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    await repo.update_notification(db.store, user_id, n["id"], status="paused")
    await edit_or_send(call, f"Напоминание «{esc(n['title'])}» отключено ⛔️\nЕго можно включить снова в списке напоминаний.",
                       ikb([[("Мои активные напоминания 📋", "rn:list")], MENU_ROW]))


@router.callback_query(F.data.startswith("ri:resume:"))
async def cb_item_resume(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    _, tz = await _tz(db, user_id)
    base = n["notification_datetime"]
    upcoming = base if base > _now() else schedule.next_occurrence(n["repeat_type"], n["repeat_interval"], base, _now(), tz)
    if upcoming is None:  # разовое напоминание с прошедшей датой — спрашиваем новую
        draft = _to_draft(n, tz)
        draft.pop("date", None), draft.pop("time", None)
        await state.update_data(rem=draft)
        await call.message.answer("Время этого напоминания уже прошло — выбери новое.")
        await proceed(call.message, state, db, user_id)
        return
    await repo.update_notification(db.store, user_id, n["id"], status="active", next_notification_datetime=upcoming)
    await edit_or_send(call, f"Напоминание «{esc(n['title'])}» снова активно ✅\nБлижайшее: {schedule.format_local(upcoming, tz)}",
                       ikb([[("Мои активные напоминания 📋", "rn:list")], MENU_ROW]))


@router.callback_query(F.data.startswith("ri:del:"))
async def cb_item_delete(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    await edit_or_send(call, f"<b>{esc(n['title'])}</b>\n\nУдалить это напоминание?",
                       ikb([[("Да, удалить", f"ri:delyes:{n['id']}")], [("Оставить", "rn:list")]]))


@router.callback_query(F.data.startswith("ri:delyes:"))
async def cb_item_delete_yes(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    await repo.update_notification(db.store, user_id, n["id"], status="deleted")
    await edit_or_send(call, f"Напоминание «{esc(n['title'])}» удалено.", ikb([[("Мои активные напоминания 📋", "rn:list")], MENU_ROW]))


# ------------------------------------------------- реакция на пришедшее напоминание
@router.callback_query(F.data.startswith("ri:done:"))
async def cb_item_done(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer("Отлично! ✅")
    await drop_keyboard(call)
    if n["repeat_type"] == "once":
        await repo.update_notification(db.store, user_id, n["id"], status="done")
        await call.message.answer("Отмечено как выполненное ✅ Так держать!")
    else:
        _, tz = await _tz(db, user_id)
        await call.message.answer(f"Отлично! ✅ Следующее напоминание — {schedule.format_local(n['next_notification_datetime'], tz)}.")


@router.callback_query(F.data.startswith("ri:snooze:"))
async def cb_item_snooze(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    rows = [[("Через 1 час", f"ri:sn:{n['id']}:60"), ("Через 3 часа", f"ri:sn:{n['id']}:180")],
            [("Завтра в это же время", f"ri:sn:{n['id']}:1440")]]
    await call.message.edit_reply_markup(reply_markup=ikb(rows))


@router.callback_query(F.data.startswith("ri:sn:"))
async def cb_item_snooze_set(call: CallbackQuery, db: Database, user_id: int) -> None:
    if (n := await _load(call, db, user_id)) is None:
        return
    await call.answer()
    await drop_keyboard(call)
    when = _now() + timedelta(minutes=int(call.data.split(":")[3]))
    _, tz = await _tz(db, user_id)
    if n["repeat_type"] == "once":
        await repo.update_notification(db.store, user_id, n["id"], status="active", next_notification_datetime=when)
    else:  # у повторяющегося расписание не трогаем — добавляем разовое «отложенное»
        await repo.create_notification(db.store, user_id, n["title"], when, "once", None, n["category"], n["material_url"])
    await call.message.answer(f"Отложил 🕒 Напомню {schedule.format_local(when, tz)}.")


# ---------------------------------------------------------------- изменение частоты
@router.callback_query(F.data == "rn:freq")
async def cb_freq(call: CallbackQuery) -> None:
    await call.answer()
    await edit_or_send(call, "Ты хочешь изменить частоту всех событий или какого-то конкретного события?",
                       ikb([[("Всех событий", "rf:all")], [("Конкретное событие", "rf:one")], [("Назад ↩️", "rn:menu")]]))


@router.callback_query(F.data == "rf:one")
async def cb_freq_one(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await state.set_state(Rem.search)
    await edit_or_send(call, "Напиши название события (можно часть названия) 👇", ikb([[("Назад ↩️", "rn:menu")]]))


@router.message(Rem.search, FREE_TEXT)
async def msg_freq_search(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    found = await repo.find_notifications(db.store, user_id, message.text.strip()[:100])
    _, tz = await _tz(db, user_id)
    if not found:
        await message.answer("Такого напоминания нет 🙏 Проверь название или открой список напоминаний.",
                             reply_markup=ikb([[("Мои активные напоминания 📋", "rn:list")], [("Назад ↩️", "rn:menu")]]))
        return
    if len(found) == 1:
        n = found[0]
        draft = _to_draft(n, tz)
        current = schedule.repeat_label(draft.pop("repeat"), draft.pop("interval", None))
        await state.update_data(rem=draft)
        await message.answer(f"Нашёл: <b>{esc(n['title'])}</b>\nТекущая частота: {current}.")
        await proceed(message, state, db, user_id)
        return
    await state.set_state(None)
    rows = [[(f"{truncate(n['title'], 28)} · {schedule.format_local(n['next_notification_datetime'], tz)[:10]}", f"ri:freq:{n['id']}")] for n in found]
    await message.answer("Нашёл несколько похожих напоминаний. Какое изменить?", reply_markup=ikb(rows + [[("Назад ↩️", "rn:menu")]]))


@router.callback_query(F.data == "rf:all")
async def cb_freq_all(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    if not await repo.list_notifications(db.store, user_id):
        await edit_or_send(call, "У тебя пока нет напоминаний.", ikb([[("Создать напоминание ⏰", "rn:new")], MENU_ROW]))
        return
    rows = [[(label, f"rfa:{code}")] for code, label in REPEAT_CHOICES if code not in ("once", "custom")]
    await edit_or_send(call, "Как часто тебе удобно получать напоминания?", ikb(rows + [[("Назад ↩️", "rn:menu")]]))


@router.callback_query(F.data.regexp(r"^rfa:(yes:)?\w+$"))
async def cb_freq_all_set(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    parts = call.data.split(":")
    code = parts[-1]
    items = await repo.list_notifications(db.store, user_id)
    if parts[1] != "yes":
        await edit_or_send(call, f"Новые настройки: все напоминания ({len(items)}) — <b>{schedule.repeat_label(code)}</b>, "
                                 "время отправки прежнее.\nПодтвердить изменения?",
                           ikb([[("Подтвердить ✅", f"rfa:yes:{code}")], [("Отменить 🚫", "rn:menu")]]))
        return
    _, tz = await _tz(db, user_id)
    for n in items:
        upcoming = schedule.next_occurrence(code, None, n["notification_datetime"], _now(), tz)
        await repo.update_notification(db.store, user_id, n["id"], repeat_type=code, repeat_interval=None,
                                       next_notification_datetime=upcoming)
    await edit_or_send(call, f"Готово! Частота всех напоминаний изменена: {schedule.repeat_label(code)} ✅",
                       ikb([[("Мои активные напоминания 📋", "rn:list")], MENU_ROW]))


# -------------------------------------------------------------- отключение / включение
@router.callback_query(F.data == "rn:off")
async def cb_off(call: CallbackQuery) -> None:
    await call.answer()
    await edit_or_send(call, "Какие напоминания хочешь отключить?", ikb(
        [[("Выбрать конкретное напоминание", "rn:offone")], [("Отключить все напоминания", "rn:offall")], [("Назад ↩️", "rn:menu")]]))


@router.callback_query(F.data == "rn:offone")
async def cb_off_one(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    items = await repo.list_notifications(db.store, user_id, statuses=("active",))
    if not items:
        await edit_or_send(call, "Активных напоминаний нет.", ikb([[("Назад ↩️", "rn:menu")]]))
        return
    rows = [[(truncate(n["title"], 40), f"ri:pause:{n['id']}")] for n in items[:20]]
    await edit_or_send(call, "Выбери напоминание, которое нужно отключить:", ikb(rows + [[("Назад ↩️", "rn:menu")]]))


@router.callback_query(F.data == "rn:offall")
async def cb_off_all(call: CallbackQuery) -> None:
    await call.answer()
    await edit_or_send(call, "Ты действительно хочешь отключить все напоминания?",
                       ikb([[("Да, отключить!", "rn:offall_yes")], [("Оставить!", "rn:menu")]]))


@router.callback_query(F.data == "rn:offall_yes")
async def cb_off_all_yes(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    await repo.set_notifications_enabled(db.store, user_id, False)
    await show_menu(call.message, state, db, user_id, call,
                    "Все напоминания отключены ⛔️ Я больше ничего не пришлю, пока ты не включишь их снова. Сами напоминания сохранены.")


@router.callback_query(F.data == "rn:on")
async def cb_on(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    _, tz = await _tz(db, user_id)
    # Пропущенное за время отключения не досылаем пачкой: повторяющиеся сдвигаем вперёд, разовые помечаем пропущенными.
    for n in await repo.list_notifications(db.store, user_id, statuses=("active",)):
        if n["next_notification_datetime"] and n["next_notification_datetime"] <= _now():
            upcoming = schedule.next_occurrence(n["repeat_type"], n["repeat_interval"], n["notification_datetime"], _now(), tz)
            if upcoming:
                await repo.update_notification(db.store, user_id, n["id"], next_notification_datetime=upcoming)
            else:
                await repo.update_notification(db.store, user_id, n["id"], status="missed")
    await repo.set_notifications_enabled(db.store, user_id, True)
    await show_menu(call.message, state, db, user_id, call, "Напоминания снова включены 🔔")


# ------------------------------------------------------------------ налоговые сроки
async def _tax_screen(call: CallbackQuery, db: Database, user_id: int) -> None:
    profile = await repo.get_profile(db.store, user_id)
    code = next((c for c, label in taxes.REGIMES.items() if label == profile.get("tax_regime")), None)
    if code is None:
        rows = [[(label, f"rnt:{c}")] for c, label in taxes.REGIMES.items()] + [[(taxes.REGIME_UNKNOWN, "rnt:none")], [("Назад ↩️", "rn:menu")]]
        await edit_or_send(call, "🧾 Напомню о сроках уплаты налогов и взносов.\nКакой у тебя налоговый режим?", ikb(rows))
        return
    lines = "\n".join(f"• {d.title}" for d in taxes.DEADLINES[code])
    note = f"\n\nℹ️ {taxes.NOTES[code]}" if code in taxes.NOTES else ""
    await edit_or_send(
        call,
        f"🧾 <b>Сроки для режима «{taxes.REGIMES[code]}»</b>\n{lines}{note}\n\n"
        f"Буду напоминать за {taxes.REMIND_DAYS_BEFORE} дня до срока в {taxes.REMIND_HOUR}:00 по твоему времени.\n\n"
        "⚠️ Это общие сроки из Налогового кодекса. Если день выпадает на выходной, срок переносится на следующий "
        "рабочий день; для отдельных случаев сроки отличаются — сверяйся с личным кабинетом налогоплательщика.",
        ikb([[("Создать напоминания ✅", "rn:taxok")], [("Сменить режим 🔃", "rn:taxpick")], [("Назад ↩️", "rn:menu")]]),
    )


@router.callback_query(F.data == "rn:tax")
async def cb_tax(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    await _tax_screen(call, db, user_id)


@router.callback_query(F.data == "rn:taxpick")
async def cb_tax_pick(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    await repo.update_profile(db.store, user_id, tax_regime=None)
    await _tax_screen(call, db, user_id)


@router.callback_query(F.data.startswith("rnt:"))
async def cb_tax_regime(call: CallbackQuery, db: Database, user_id: int) -> None:
    await call.answer()
    code = call.data.split(":", 1)[1]
    if code == "none":
        rows = [[("Задать вопрос о налоговых режимах ❓", "m:questions")], [("Назад ↩️", "rn:menu")]]
        calculators = await search.search_materials(db.store, "калькулятор выбора системы налогообложения", kinds=["calculator"], limit=1)
        if calculators and calculators[0].get("url"):
            rows.insert(0, [("Калькулятор выбора режима 🔢", with_utm(calculators[0]["url"], "reminder"))])
        await edit_or_send(call, "Ничего страшного! Сначала стоит определиться с режимом — в этом помогут материалы «Альфа-Курса». "
                                 "Когда выберешь режим, возвращайся — настрою напоминания.", ikb(rows))
        return
    await repo.update_profile(db.store, user_id, tax_regime=taxes.REGIMES[code])
    await _tax_screen(call, db, user_id)


async def create_tax_reminders(db: Database, user_id: int, code: str, tz) -> int:
    created = 0
    today = _now().astimezone(tz).date()
    for d in taxes.DEADLINES.get(code, []):
        title = f"🧾 {d.title}"
        if await repo.has_active_notification(db.store, user_id, title):
            continue  # повторное нажатие не создаёт дублей
        if d.repeat == "yearly":
            remind_day = date(today.year, d.month, d.day) - timedelta(days=taxes.REMIND_DAYS_BEFORE)
        else:
            remind_day = today.replace(day=d.day - taxes.REMIND_DAYS_BEFORE)
        first = schedule.first_occurrence(d.repeat, None, remind_day, time(taxes.REMIND_HOUR, 0), tz, _now())
        await repo.create_notification(db.store, user_id, title, first, d.repeat, None, "Важное событие в бизнесе")
        created += 1
    return created


@router.callback_query(F.data == "rn:taxok")
async def cb_tax_ok(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    profile = await repo.get_profile(db.store, user_id)
    code = next((c for c, label in taxes.REGIMES.items() if label == profile.get("tax_regime")), None)
    if code is None:
        await _tax_screen(call, db, user_id)
        return
    if not profile.get("timezone"):
        await state.set_state(Rem.city)
        await state.update_data(tz_return="tax")
        await edit_or_send(call, "Укажи свой город, чтобы я мог правильно определить время отправки напоминаний 🏙")
        return
    created = await create_tax_reminders(db, user_id, code, get_tz(profile["timezone"]))
    text = (f"Готово! Создал напоминаний: {created} ✅ Я буду напоминать тебе заранее." if created
            else "Эти напоминания у тебя уже есть ✅")
    await edit_or_send(call, text, ikb([[("Мои активные напоминания 📋", "rn:list")], MENU_ROW]))


# ----------------------------------------------------------- город и часовой пояс
OFFSETS = [(-1, "Калининград"), (0, "Москва"), (1, "Самара"), (2, "Екатеринбург"), (3, "Омск"), (4, "Новосибирск"),
           (5, "Иркутск"), (6, "Якутск"), (7, "Владивосток"), (8, "Магадан"), (9, "Камчатка")]


@router.callback_query(F.data == "pf:city")
async def cb_city(call: CallbackQuery, state: FSMContext) -> None:
    await call.answer()
    await state.set_state(Rem.city)
    await state.update_data(tz_return="profile")
    await edit_or_send(call, "В каком городе ты находишься? По нему я определю часовой пояс для напоминаний 🏙")


async def _after_timezone(message: Message, state: FSMContext, db: Database, user_id: int, tz_name: str) -> None:
    target = (await state.get_data()).get("tz_return")
    await state.set_state(None)
    await message.answer(f"Часовой пояс сохранён: {describe_tz(tz_name)} ✅")
    if target == "reminder":
        await proceed(message, state, db, user_id)
    elif target == "tax":
        profile = await repo.get_profile(db.store, user_id)
        code = next((c for c, label in taxes.REGIMES.items() if label == profile.get("tax_regime")), None)
        created = await create_tax_reminders(db, user_id, code, get_tz(tz_name)) if code else 0
        await message.answer(f"Готово! Создал напоминаний: {created} ✅",
                             reply_markup=ikb([[("Мои активные напоминания 📋", "rn:list")], MENU_ROW]))
    else:
        await show_profile(message, db, user_id)


@router.message(Rem.city, FREE_TEXT)
async def msg_city(message: Message, state: FSMContext, db: Database, user_id: int) -> None:
    text = message.text.strip()[:100]
    tz_name = resolve_timezone(text)
    if tz_name:
        fields = {"timezone": tz_name}
        if not tz_name.startswith(("+", "-")) or not any(ch.isdigit() for ch in text):
            fields["city"] = text
        await repo.update_profile(db.store, user_id, **fields)
        await _after_timezone(message, state, db, user_id, tz_name)
        return
    await repo.update_profile(db.store, user_id, city=text)
    rows = [[(f"{name} (МСК{'' if off == 0 else format(off, '+d')})", f"tz:{(off + 3) * 60}") for off, name in OFFSETS[i:i + 2]]
            for i in range(0, len(OFFSETS), 2)]
    await message.answer(
        f"Город «{esc(text)}» запомнил, но его часового пояса в моём справочнике нет 🙏\n"
        "Выбери разницу с Москвой или напиши смещение, например «UTC+1».", reply_markup=ikb(rows))


@router.callback_query(F.data.startswith("tz:"))
async def cb_timezone(call: CallbackQuery, state: FSMContext, db: Database, user_id: int) -> None:
    await call.answer()
    tz_name = format_offset(int(call.data.split(":", 1)[1]))
    await repo.update_profile(db.store, user_id, timezone=tz_name)
    await drop_keyboard(call)
    await _after_timezone(call.message, state, db, user_id, tz_name)
