"""Планировщик напоминаний.

Локально run_scheduler вызывает одну пачку примерно раз в 30 секунд.
На Vercel Hobby process_all_due вызывается раз в сутки и забирает все просроченные.
Итоговый статус пишется только после успешной отправки. До отправки строка занята
статусом sending, чтобы параллельный запуск не отправил её второй раз.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError

from . import repo, schedule
from .config import Settings
from .db import Database
from .handlers.common import ikb
from .render import with_utm
from .textutil import esc
from .timezones import get_tz

log = logging.getLogger(__name__)

# Занятая строка старше этого срока считается оборванной: суточный cron сам себя не повторяет.
_STALE_SENDING = "2 hours"

_DUE_SQL = f"""
SELECT n.*, u.telegram_id, p.timezone
FROM bot.notifications n
JOIN bot.users u ON u.id = n.user_id
LEFT JOIN bot.user_profiles p ON p.user_id = u.id
WHERE u.notifications_enabled
  AND ($1::bigint IS NULL OR u.telegram_id = $1)
  AND NOT (n.id = ANY($2::bigint[]))
  AND (
        (n.status = 'active' AND n.next_notification_datetime <= now())
     OR (n.status = 'sending' AND n.updated_at <= now() - interval '{_STALE_SENDING}'
         AND n.next_notification_datetime <= now())
  )
ORDER BY n.next_notification_datetime
LIMIT 50
FOR UPDATE OF n SKIP LOCKED
"""


def notification_text(row) -> str:
    study = (row["category"] or "") in ("Продолжить обучение", "Изучить определённый материал")
    tail = "Самое время вернуться к обучению!" if study else "Не откладывай — это важно для твоего бизнеса!"
    return f"⏰ <b>Напоминание!</b>\n«{esc(row['title'])}»\n{tail}"


def notification_kb(row):
    rows = []
    if row["material_url"]:
        rows.append([("Открыть материал 🔗", with_utm(row["material_url"], "reminder"))])
    rows.append([("Выполнено ✅", f"ri:done:{row['id']}"), ("Отложить 🕒", f"ri:snooze:{row['id']}")])
    return ikb(rows)


async def _release(db: Database, row_id: int) -> None:
    await db.store.execute(
        "UPDATE bot.notifications SET status = 'active', updated_at = now() WHERE id = $1 AND status = 'sending'",
        row_id,
    )


async def _mark_sent(db: Database, row, now: datetime, cfg: Settings) -> None:
    tz = get_tz(row["timezone"], cfg.default_timezone)
    upcoming = schedule.next_occurrence(
        row["repeat_type"], row["repeat_interval"], row["notification_datetime"], now, tz,
    )
    await db.store.execute(
        "UPDATE bot.notifications SET last_sent_at = $2, next_notification_datetime = $3, status = $4, "
        "updated_at = now() WHERE id = $1 AND status = 'sending'",
        row["id"], now, upcoming, "active" if upcoming else "sent",
    )


async def _process_batch(
    bot: Bot, db: Database, cfg: Settings, only_telegram_id: int | None, skip_ids: list[int],
) -> tuple[int, list[int]]:
    """Занимает до 50 просроченных строк, отправляет их и возвращает (успешно, id с ошибкой)."""
    now = datetime.now(timezone.utc)
    async with db.store.acquire() as conn:
        async with conn.transaction():
            due = await conn.fetch(_DUE_SQL, only_telegram_id, skip_ids)
            claimed = []
            for row in due:
                result = await conn.execute(
                    "UPDATE bot.notifications SET status = 'sending', updated_at = now() "
                    "WHERE id = $1 AND status IN ('active', 'sending')",
                    row["id"],
                )
                if result.endswith("1"):
                    claimed.append(row)
    sent = 0
    failed: list[int] = []
    for row in claimed:
        try:
            await bot.send_message(row["telegram_id"], notification_text(row), reply_markup=notification_kb(row))
        except TelegramForbiddenError:
            log.info("Пользователь %s заблокировал бота, отключаю его напоминания", row["user_id"])
            await repo.set_notifications_enabled(db.store, row["user_id"], False)
            await _release(db, row["id"])
            failed.append(row["id"])
            continue
        except TelegramAPIError:
            log.exception("Не удалось отправить напоминание %s", row["id"])
            await _release(db, row["id"])
            failed.append(row["id"])
            continue
        except Exception:
            log.exception("Не удалось отправить напоминание %s", row["id"])
            await _release(db, row["id"])
            failed.append(row["id"])
            continue
        await _mark_sent(db, row, now, cfg)
        if row["material_url"]:
            await db.store.execute(
                "INSERT INTO bot.link_events (user_id, kind, source, url) VALUES ($1, 'reminder', 'reminder', $2)",
                row["user_id"], row["material_url"],
            )
        sent += 1
    return sent, failed


async def process_due(bot: Bot, db: Database, cfg: Settings, only_telegram_id: int | None = None) -> int:
    """Одна пачка. Возвращает число успешно отправленных напоминаний.

    only_telegram_id ограничивает выборку одним пользователем (нужно консольному режиму).
    Ошибки этой пачки остаются active и попадут в следующий вызов.
    """
    sent, _failed = await _process_batch(bot, db, cfg, only_telegram_id, [])
    return sent


async def process_all_due(bot: Bot, db: Database, cfg: Settings) -> int:
    """Все просроченные напоминания. Неуспешные в этом запуске больше не берутся."""
    skip: list[int] = []
    total = 0
    while True:
        sent, failed = await _process_batch(bot, db, cfg, None, skip)
        total += sent
        skip.extend(failed)
        if sent == 0:
            break
    return total


async def run_scheduler(bot: Bot, db: Database, cfg: Settings) -> None:
    log.info("Планировщик напоминаний запущен (проверка каждые %s с)", cfg.scheduler_interval)
    while True:
        try:
            sent = await process_due(bot, db, cfg)
            if sent:
                log.info("Отправлено напоминаний: %s", sent)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — планировщик не должен останавливаться из-за разовой ошибки
            log.exception("Ошибка в планировщике напоминаний")
        await asyncio.sleep(cfg.scheduler_interval)
