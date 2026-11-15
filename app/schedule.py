"""Логика времени для напоминаний: разбор даты и времени из текста, расчёт следующего срабатывания."""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta, timezone, tzinfo

REPEAT_LABELS = {
    "once": "один раз",
    "daily": "каждый день",
    "weekdays": "по будням",
    "weekly": "раз в неделю",
    "monthly": "раз в месяц",
    "yearly": "раз в год",
    "custom": "своя частота",
}
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_WEEKDAY_STEMS = ("понедельник", "вторник", "сред", "четверг", "пятниц", "суббот", "воскресень")
_MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр")
_MONTH_RE = r"(январ[яь]|феврал[яь]|марта?|апрел[яь]|ма[яй]|июн[яь]|июл[яь]|августа?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])"

_DATE_NUM = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)")
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DATE_TEXT = re.compile(r"(?<!\d)(\d{1,2})\s+" + _MONTH_RE + r"(?:\s+(\d{4}))?", re.I)
_REL_DAYS = re.compile(r"через\s+(\d+)\s*(дн|день|дня|недел)", re.I)
_REL_SHORT = re.compile(r"через\s+(\d+)?\s*(час|мин)", re.I)
_TIME_HM = re.compile(r"(?<![\d.])([01]?\d|2[0-3])[:.]([0-5]\d)(?![\d.])")
_TIME_H = re.compile(r"\bв\s+([01]?\d|2[0-3])(?:\s*(?:час\w*|ч\b))?(?:\s+(утра|дня|вечера|ночи))?(?![\d:.])", re.I)


def repeat_label(repeat_type: str, interval: int | None = None) -> str:
    if repeat_type == "custom" and interval:
        return f"раз в {interval} дн."
    return REPEAT_LABELS.get(repeat_type, repeat_type)


def parse_date(text: str, today: date) -> date | None:
    """Дата из текста: «завтра», «25.12», «25.12.2026», «5 мая», «в пятницу», «через 3 дня»."""
    low = text.lower().replace("ё", "е")
    if "послезавтра" in low:
        return today + timedelta(days=2)
    if "завтра" in low:
        return today + timedelta(days=1)
    if "сегодня" in low:
        return today
    if m := _REL_DAYS.search(low):
        days = int(m.group(1)) * (7 if m.group(2).startswith("недел") else 1)
        return today + timedelta(days=days) if days <= 3660 else None
    if m := _DATE_ISO.search(low):
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if m := _DATE_NUM.search(low):
        day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
        if year:
            return _safe_date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        return _next_yearly(today, month, day)
    if m := _DATE_TEXT.search(low):
        month = _month_number(m.group(2))
        if m.group(3):
            return _safe_date(int(m.group(3)), month, int(m.group(1)))
        return _next_yearly(today, month, int(m.group(1)))
    for index, stem in enumerate(_WEEKDAY_STEMS):
        if re.search(rf"\b{stem}\w*", low):
            delta = (index - today.weekday()) % 7 or 7
            return today + timedelta(days=delta)
    return None


def _month_number(word: str) -> int:
    word = word.lower()
    if word in ("мая", "май"):
        return 5
    if word.startswith("март"):
        return 3
    return next(i for i, stem in enumerate(_MONTHS, 1) if stem != "ма" and word.startswith(stem))


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _next_yearly(today: date, month: int, day: int) -> date | None:
    candidate = _safe_date(today.year, month, day)
    if candidate is None:
        return None
    return candidate if candidate >= today else _safe_date(today.year + 1, month, day)


def parse_time(text: str) -> time | None:
    """Время из текста: «10:30», «9.00», «в 9», «в 7 вечера»."""
    low = text.lower()
    if m := _TIME_HM.search(low):
        return time(int(m.group(1)), int(m.group(2)))
    if m := _TIME_H.search(low):
        hour, part = int(m.group(1)), m.group(2)
        if part in ("вечера", "дня") and hour < 12:
            hour += 12
        return time(hour % 24, 0)
    if re.fullmatch(r"\s*([01]?\d|2[0-3])\s*", low):
        return time(int(low), 0)
    return None


def parse_relative(text: str, now: datetime) -> datetime | None:
    """«через 2 часа», «через 30 минут», «через час»."""
    if m := _REL_SHORT.search(text.lower()):
        amount = int(m.group(1) or 1)
        delta = timedelta(hours=amount) if m.group(2).startswith("час") else timedelta(minutes=amount)
        return now + delta if delta <= timedelta(days=30) else None
    return None


_STRIP_PATTERNS = (
    r"^\s*(пожалуйста[,\s]*)?(напомни(те)?|напоминай(те)?|напомнить|поставь напоминание|создай напоминание)\s*(мне\s+)?(пожалуйста\s+)?",
    r"\b(сегодня|завтра|послезавтра|ежедневно|еженедельно|ежемесячно|ежегодно|по будням)\b",
    r"\b(кажд\w+\s+(день|утро|вечер|недел\w*|месяц|год|будн\w*\s*день|рабоч\w*\s*день)|раз в (неделю|месяц|год))\b", r"через\s+\d*\s*(час\w*|мин\w*|дн\w*|день|недел\w*)",
    _DATE_ISO.pattern, _DATE_NUM.pattern, r"(?<!\d)\d{1,2}\s+" + _MONTH_RE + r"(\s+\d{4})?(\s+года)?",
    r"\bв[о]?\s+(" + "|".join(s + r"\w*" for s in _WEEKDAY_STEMS) + r")", r"\b(в|к|на)\s+([01]?\d|2[0-3])[:.][0-5]\d",
    _TIME_HM.pattern, _TIME_H.pattern, r"^\s*(о том,?\s+)?(что(бы)?\s+)?(мне\s+)?(нужно|надо)?\s*", r"\s+(в|на|к|о|об)\s*$",
)


def extract_title(text: str) -> str:
    """«Напомни завтра в 10 заплатить налог» → «Заплатить налог»."""
    result = text.strip()
    for pattern in _STRIP_PATTERNS:
        result = re.sub(pattern, " ", result, flags=re.I)
    result = re.sub(r"\s+", " ", result).strip(" ,.;:-—")
    return result[:1].upper() + result[1:] if result else ""


def guess_repeat(text: str) -> str | None:
    low = text.lower()
    if re.search(r"кажд(ый|ое|ую)\s+(будн|рабоч)|по будням", low):
        return "weekdays"
    if re.search(r"кажд(ый|ое)\s+(день|утро|вечер)|ежедневно", low):
        return "daily"
    if re.search(r"кажд(ую|ый|ое)\s+(недел|понедельник|вторник|сред|четверг|пятниц|суббот|воскресень)|еженедельно|раз в неделю", low):
        return "weekly"
    if re.search(r"кажд(ый|ое)\s+месяц|ежемесячно|раз в месяц", low):
        return "monthly"
    if re.search(r"кажд(ый|ое)\s+год|ежегодно|раз в год", low):
        return "yearly"
    return None


def to_utc(day: date, at: time, tz: tzinfo) -> datetime:
    return datetime.combine(day, at, tzinfo=tz).astimezone(timezone.utc)


def _matches(repeat_type: str, interval: int | None, base: date, day: date) -> bool:
    if repeat_type == "daily":
        return True
    if repeat_type == "weekdays":
        return day.weekday() < 5
    if repeat_type == "weekly":
        return day.weekday() == base.weekday()
    if repeat_type == "monthly":  # 31-е число в коротком месяце → последний день месяца
        return day.day == min(base.day, calendar.monthrange(day.year, day.month)[1])
    if repeat_type == "yearly":
        return day.month == base.month and day.day == min(base.day, calendar.monthrange(day.year, day.month)[1])
    if repeat_type == "custom":
        return (day - base).days % max(interval or 1, 1) == 0
    return False


def next_occurrence(repeat_type: str, interval: int | None, base_utc: datetime, after_utc: datetime, tz: tzinfo) -> datetime | None:
    """Ближайшее срабатывание строго после after_utc. Локальное время суток сохраняется (в т. ч. при переводе часов)."""
    if repeat_type == "once":
        return None
    base_local = base_utc.astimezone(tz)
    day = max(after_utc.astimezone(tz).date(), base_local.date())
    for _ in range(800):
        if _matches(repeat_type, interval, base_local.date(), day):
            candidate = to_utc(day, base_local.time().replace(tzinfo=None), tz)
            if candidate > after_utc:
                return candidate
        day += timedelta(days=1)
    return None


def first_occurrence(repeat_type: str, interval: int | None, start_day: date, at: time, tz: tzinfo, now_utc: datetime) -> datetime:
    """Первое срабатывание нового напоминания: не раньше текущего момента."""
    first = to_utc(start_day, at, tz)
    if repeat_type == "once" or first > now_utc:
        if repeat_type == "weekdays" and first.astimezone(tz).weekday() >= 5:
            return next_occurrence(repeat_type, interval, first, first, tz) or first
        return first
    return next_occurrence(repeat_type, interval, first, now_utc, tz) or first


def format_local(dt_utc: datetime | None, tz: tzinfo) -> str:
    if dt_utc is None:
        return "—"
    local = dt_utc.astimezone(tz)
    return f"{local:%d.%m.%Y} ({WEEKDAYS[local.weekday()][:2]}) в {local:%H:%M}"
