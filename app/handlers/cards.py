"""Отправка карточек материалов с кнопками."""
from __future__ import annotations

from typing import Any, Sequence

from aiogram.types import InlineKeyboardMarkup, Message

from .. import repo
from ..constants import KIND_GO
from ..db import Database
from ..render import card, with_utm
from .common import ikb


def card_kb(m: dict[str, Any], source: str, back: tuple[str, str] | None = None) -> InlineKeyboardMarkup:
    rows: list[list[tuple[str, str]]] = []
    url = with_utm(m.get("url"), source)
    if url:
        rows.append([(KIND_GO.get(m["kind"], "Перейти к материалу 🔗"), url)])
    rows.append([("Подобрать похожее 📖", f"sim:{m['id']}"), ("Напомнить ⏰", f"rm:{m['id']}")])
    if back:
        rows.append([back])
    return ikb(rows)


async def send_cards(
    message: Message, db: Database, user_id: int, materials: Sequence[dict[str, Any]], source: str,
    reasons: Sequence[str] | None = None, back: tuple[str, str] | None = ("Вернуться к поиску 🔎", "mt:back"),
) -> None:
    for i, m in enumerate(materials):
        reason = reasons[i] if reasons and i < len(reasons) else None
        await message.answer(card(m, reason=reason, number=i + 1 if len(materials) > 1 else None),
                             reply_markup=card_kb(m, source, back), disable_web_page_preview=True)
    await repo.log_links(db.store, user_id, materials, source)
