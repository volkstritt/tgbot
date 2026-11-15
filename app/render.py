"""Оформление карточек материалов и ссылок."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .config import settings
from .constants import KIND_EMOJI, KIND_LABEL
from .textutil import esc, plural, truncate

# Заполняется при старте из bot.meta (название и цена подписки берутся из базы платформы).
SUBSCRIPTION: dict[str, str | None] = {"title": None, "price": None}


def with_utm(url: str | None, source: str) -> str | None:
    """Добавляет UTM-метки: по ним платформа видит переходы из бота и их сценарий (поиск, консультация…)."""
    if not url or not settings.utm_enabled:
        return url
    params = urlencode({"utm_source": "telegram", "utm_medium": "alfa_assistant_bot", "utm_campaign": source})
    return f"{url}{'&' if '?' in url else '?'}{params}"


def subscription_url() -> str:
    return f"{settings.site_base_url}/subscriptions/"


def work_calendar_url() -> str:
    return f"{settings.site_base_url}/work-calendar/"


def money(value: int) -> str:
    return f"{value:,}".replace(",", " ") + " ₽"


def access_text(m: dict[str, Any]) -> str:
    """Стоимость или условия доступа — только по данным платформы."""
    if m["access"] == "paid":
        text = f"платно, {money(m['cost'])}" if m.get("cost") else "платно, цена — на странице материала"
    elif m["access"] == "subscription":
        name = f" «{SUBSCRIPTION['title']}»" if SUBSCRIPTION["title"] else ""
        price = f" (от {money(int(SUBSCRIPTION['price']))} в месяц)" if SUBSCRIPTION["price"] else ""
        text = f"по подписке{name}{price}"
    else:
        text = "бесплатно"
    if m.get("is_partner"):
        text += ", партнёрский курс"
    if m.get("is_closed"):
        text += " · закрытый материал, условия доступа — на странице"
    return text


def short_line(m: dict[str, Any]) -> str:
    """Одна строка для списков: «🎓 Курс «…» — бесплатно»."""
    line = f"{KIND_EMOJI.get(m['kind'], '•')} {KIND_LABEL.get(m['kind'], '')} «{esc(m['title'])}»"
    if m["kind"] in ("course", "podcast"):
        line += f" — {esc(access_text(m))}"
    return line


def linked_line(m: dict[str, Any], source: str) -> str:
    url = with_utm(m.get("url"), source)
    title = f'<a href="{esc(url)}">{esc(m["title"])}</a>' if url else esc(m["title"])
    tail = f" — {esc(access_text(m))}" if m["kind"] == "course" else ""
    return f"{KIND_EMOJI.get(m['kind'], '•')} {KIND_LABEL.get(m['kind'], '')}: {title}{tail}"


def card(m: dict[str, Any], reason: str | None = None, number: int | None = None) -> str:
    """Карточка материала. Для платных материалов подробное содержание не раскрывается."""
    kind = m["kind"]
    paid = m["access"] != "free" or m.get("is_closed")
    head = f"{KIND_EMOJI.get(kind, '')} <b>{f'{number}. ' if number else ''}{esc(m['title'])}</b>"
    lines = [head, f"<i>{KIND_LABEL.get(kind, 'Материал')}</i>"]
    description = truncate(m.get("description"), 260 if paid else 380)
    if description:
        lines.append(("Чем полезен: " if paid and kind == "course" else "") + esc(description))

    if kind == "course":
        if not paid and m.get("benefits"):
            lines.append(f"<b>Что изучишь:</b> {esc(truncate(m['benefits'], 300))}")
        duration = ", ".join(x for x in (m.get("duration"), plural(m["lessons"], "урок", "урока", "уроков") if m.get("lessons") else None) if x)
        if duration:
            lines.append(f"<b>Продолжительность:</b> {esc(duration)}")
        if m.get("audience"):
            lines.append(f"<b>Кому подойдёт:</b> {esc(truncate(m['audience'], 260))}")
        elif m.get("level"):
            lines.append("<b>Кому подойдёт:</b> " + ("тем, у кого уже есть опыт" if m["level"] == "advanced" else "новичкам, опыт не нужен"))
        lines.append(f"<b>Стоимость:</b> {esc(access_text(m))}")
        if m.get("is_certified"):
            lines.append("🎖 После прохождения выдаётся сертификат")
    elif kind == "article":
        if m.get("duration"):
            lines.append(f"<b>Время чтения:</b> {esc(m['duration'])}")
        if m.get("authors"):
            lines.append(f"<b>Автор:</b> {esc(m['authors'])}")
    elif kind == "webinar":
        if m.get("benefits"):
            lines.append(f"<b>Основные темы:</b> {esc(truncate(m['benefits'], 300))}")
        if m.get("starts_at"):
            local = m["starts_at"].astimezone(ZoneInfo("Europe/Moscow"))
            lines.append(f"<b>Дата и время:</b> {local:%d.%m.%Y в %H:%M} (МСК)")
        if m.get("duration"):
            lines.append(f"<b>Продолжительность:</b> {esc(m['duration'])}")
        if m.get("authors"):
            lines.append(f"<b>Спикер:</b> {esc(m['authors'])}")
    elif kind == "podcast":
        if m.get("duration"):
            lines.append(f"<b>Время прослушивания:</b> {esc(m['duration'])}")
        if m.get("authors"):
            lines.append(f"<b>Автор или выступающий:</b> {esc(m['authors'])}")
        lines.append(f"<b>Доступ:</b> {esc(access_text(m))}")
    elif kind == "document" and m.get("duration"):
        lines.append(f"<b>Формат файла:</b> {esc(m['duration'])}")

    if reason:
        lines.append(f"💡 <i>{esc(reason)}</i>")
    if not m.get("url"):
        lines.append("Ссылки на этот материал пока нет — переход недоступен.")
    return "\n".join(lines)
