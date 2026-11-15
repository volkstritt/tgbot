"""Запросы к служебным таблицам бота (схема bot): пользователи, профили, история, оценки, напоминания."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Sequence

import asyncpg

PROFILE_FIELDS = ("city", "timezone", "business_area", "business_stage", "team_size",
                  "business_tasks", "learning_interests", "tax_regime", "onboarding_step")


# ------------------------------------------------------------------ пользователи
async def ensure_user(pool: asyncpg.Pool, telegram_id: int) -> tuple[int, bool]:
    """Возвращает (id пользователя, создан ли он сейчас). Повторный /start дублей не создаёт."""
    row = await pool.fetchrow(
        """
        INSERT INTO bot.users (telegram_id) VALUES ($1)
        ON CONFLICT (telegram_id) DO UPDATE SET updated_at = bot.users.updated_at
        RETURNING id, (xmax = 0) AS created
        """,
        telegram_id,
    )
    await pool.execute("INSERT INTO bot.user_profiles (user_id) VALUES ($1) ON CONFLICT (user_id) DO NOTHING", row["id"])
    return row["id"], row["created"]


async def get_user(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow("SELECT * FROM bot.users WHERE id = $1", user_id)


async def set_notifications_enabled(pool: asyncpg.Pool, user_id: int, enabled: bool) -> None:
    await pool.execute("UPDATE bot.users SET notifications_enabled = $2, updated_at = now() WHERE id = $1", user_id, enabled)


async def delete_user(pool: asyncpg.Pool, user_id: int) -> None:
    await pool.execute("DELETE FROM bot.users WHERE id = $1", user_id)


async def get_profile(pool: asyncpg.Pool, user_id: int) -> dict[str, Any]:
    row = await pool.fetchrow("SELECT * FROM bot.user_profiles WHERE user_id = $1", user_id)
    return dict(row) if row else {}


async def update_profile(pool: asyncpg.Pool, user_id: int, **fields: Any) -> None:
    """Обновляет существующую запись профиля (новая не создаётся)."""
    fields = {k: v for k, v in fields.items() if k in PROFILE_FIELDS}
    if not fields:
        return
    sets = ", ".join(f"{name} = ${i + 2}" for i, name in enumerate(fields))
    await pool.execute(
        f"UPDATE bot.user_profiles SET {sets}, updated_at = now() WHERE user_id = $1", user_id, *fields.values()
    )
    await pool.execute("UPDATE bot.users SET updated_at = now() WHERE id = $1", user_id)


# ----------------------------------------------------------------------- диалоги
async def add_dialog(pool: asyncpg.Pool, user_id: int, message: str, response: str | None, scenario: str = "qa") -> int:
    return await pool.fetchval(
        "INSERT INTO bot.dialog_history (user_id, scenario, message_text, response_text) VALUES ($1, $2, $3, $4) RETURNING id",
        user_id, scenario, message[:4000], (response or "")[:8000],
    )


async def recent_dialogs(pool: asyncpg.Pool, user_id: int, limit: int = 3, minutes: int = 60) -> list[asyncpg.Record]:
    rows = await pool.fetch(
        """
        SELECT message_text, response_text FROM bot.dialog_history
        WHERE user_id = $1 AND scenario = 'qa' AND created_at > now() - make_interval(mins => $3)
        ORDER BY created_at DESC LIMIT $2
        """,
        user_id, limit, minutes,
    )
    return list(reversed(rows))


async def add_feedback(pool: asyncpg.Pool, user_id: int, dialog_id: int | None, rating: int, comment: str | None = None) -> None:
    await pool.execute(
        """
        INSERT INTO bot.answer_feedback (user_id, dialog_id, rating, comment) VALUES ($1, $2, $3, $4)
        ON CONFLICT (user_id, dialog_id) DO UPDATE SET rating = EXCLUDED.rating,
            comment = coalesce(EXCLUDED.comment, bot.answer_feedback.comment)
        """,
        user_id, dialog_id, rating, comment,
    )


async def log_links(pool: asyncpg.Pool, user_id: int, materials: Sequence[dict[str, Any]], source: str) -> None:
    rows = [(user_id, m["id"], m["kind"], source, m.get("url")) for m in materials if m.get("url")]
    if rows:
        await pool.executemany(
            "INSERT INTO bot.link_events (user_id, material_id, kind, source, url) VALUES ($1, $2, $3, $4, $5)", rows
        )


# ------------------------------------------------------------------- напоминания
async def create_notification(
    pool: asyncpg.Pool, user_id: int, title: str, when: datetime, repeat_type: str = "once",
    repeat_interval: int | None = None, category: str | None = None, material_url: str | None = None,
) -> int:
    return await pool.fetchval(
        """
        INSERT INTO bot.notifications (user_id, title, category, material_url, notification_datetime,
                                       repeat_type, repeat_interval, next_notification_datetime)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $5) RETURNING id
        """,
        user_id, title[:300], category, material_url, when, repeat_type, repeat_interval,
    )


async def list_notifications(pool: asyncpg.Pool, user_id: int, statuses: Sequence[str] = ("active", "paused")) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        SELECT * FROM bot.notifications WHERE user_id = $1 AND status = ANY($2::text[])
        ORDER BY (status = 'active') DESC, next_notification_datetime NULLS LAST, id
        """,
        user_id, list(statuses),
    )


async def get_notification(pool: asyncpg.Pool, user_id: int, notification_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT * FROM bot.notifications WHERE id = $1 AND user_id = $2 AND status <> 'deleted'", notification_id, user_id
    )


async def find_notifications(pool: asyncpg.Pool, user_id: int, text: str) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        SELECT * FROM bot.notifications
        WHERE user_id = $1 AND status IN ('active', 'paused') AND title ILIKE '%' || $2 || '%'
        ORDER BY next_notification_datetime NULLS LAST LIMIT 10
        """,
        user_id, text.replace("%", "").replace("_", " ").strip(),
    )


async def update_notification(pool: asyncpg.Pool, user_id: int, notification_id: int, **fields: Any) -> bool:
    allowed = {"title", "notification_datetime", "repeat_type", "repeat_interval", "status",
               "next_notification_datetime", "last_sent_at", "material_url"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return False
    sets = ", ".join(f"{name} = ${i + 3}" for i, name in enumerate(fields))
    result = await pool.execute(
        f"UPDATE bot.notifications SET {sets}, updated_at = now() WHERE id = $1 AND user_id = $2 AND status <> 'deleted'",
        notification_id, user_id, *fields.values(),
    )
    return result.endswith("1")


async def has_active_notification(pool: asyncpg.Pool, user_id: int, title: str) -> bool:
    return bool(await pool.fetchval(
        "SELECT 1 FROM bot.notifications WHERE user_id = $1 AND title = $2 AND status IN ('active', 'paused') LIMIT 1",
        user_id, title,
    ))
