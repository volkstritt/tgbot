"""Хранилище шагов диалога в PostgreSQL.

Нужно вебхуку на Vercel: память процесса между запросами не сохраняется.
Локальный polling и тесты по-прежнему используют MemoryStorage.
Классы состояний сценариев здесь не объявляются.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

import asyncpg
from aiogram.exceptions import DataNotDictLikeError
from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

_KEY = """bot_id, chat_id, user_id, thread_id, business_connection_id, destiny"""


def _parts(key: StorageKey) -> tuple[int, int, int, int, str, str]:
    return (
        key.bot_id,
        key.chat_id,
        key.user_id,
        key.thread_id or 0,
        key.business_connection_id or "",
        key.destiny or "default",
    )


class PostgresStorage(BaseStorage):
    """Состояние и данные FSM в bot.dialog_state. Пул принадлежит Database и здесь не закрывается."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        value = state.state if isinstance(state, State) else state
        await self.pool.execute(
            f"""
            INSERT INTO bot.dialog_state ({_KEY}, state)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT ({_KEY}) DO UPDATE
            SET state = EXCLUDED.state, updated_at = now()
            """,
            *_parts(key), value,
        )

    async def get_state(self, key: StorageKey) -> str | None:
        return await self.pool.fetchval(
            f"SELECT state FROM bot.dialog_state WHERE ({_KEY}) = ($1, $2, $3, $4, $5, $6)",
            *_parts(key),
        )

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        if not isinstance(data, dict):
            raise DataNotDictLikeError(f"Data must be a dict or dict-like object, got {type(data).__name__}")
        payload = json.dumps(data, ensure_ascii=False)
        await self.pool.execute(
            f"""
            INSERT INTO bot.dialog_state ({_KEY}, data)
            VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
            ON CONFLICT ({_KEY}) DO UPDATE
            SET data = EXCLUDED.data, updated_at = now()
            """,
            *_parts(key), payload,
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        raw = await self.pool.fetchval(
            f"SELECT data FROM bot.dialog_state WHERE ({_KEY}) = ($1, $2, $3, $4, $5, $6)",
            *_parts(key),
        )
        if raw is None or raw == "":
            return {}
        if isinstance(raw, str):
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {}
        return dict(raw)

    async def close(self) -> None:
        return None
