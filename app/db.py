"""Подключение к PostgreSQL: ожидание готовности, пулы, создание служебной схемы."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

from .config import Settings

log = logging.getLogger(__name__)
SQL_DIR = Path(__file__).parent / "sql"


class Database:
    """Два пула: catalog — база «Альфа-Курса» (только чтение), store — таблицы бота (схема bot)."""

    def __init__(self, catalog: asyncpg.Pool, store: asyncpg.Pool) -> None:
        self.catalog = catalog
        self.store = store

    async def close(self) -> None:
        await self.catalog.close()
        if self.store is not self.catalog:
            await self.store.close()


def _pool_bounds(cfg: Settings) -> tuple[int, int]:
    maximum = max(1, cfg.db_pool_max)
    minimum = min(max(0, cfg.db_pool_min), maximum)
    return minimum, maximum


def _split_ssl(dsn: str) -> tuple[str, bool | None]:
    """asyncpg не принимает libpq-параметр sslmode. Переносим его в аргумент ssl."""
    parts = urlsplit(dsn)
    ssl_mode = None
    kept = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key in {"sslmode", "ssl"}:
            ssl_mode = value.lower()
        elif key == "channel_binding":
            continue
        else:
            kept.append((key, value))
    clean = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))
    if ssl_mode is None:
        return clean, None
    if ssl_mode in {"disable", "false", "0", "off"}:
        return clean, False
    if ssl_mode in {"allow", "prefer"}:
        return clean, None
    return clean, True


async def _connect_with_retry(dsn: str, wait_seconds: int, label: str, min_size: int, max_size: int) -> asyncpg.Pool:
    """Ждём, пока БД поднимется (контейнер с Postgres может стартовать дольше бота)."""
    clean, ssl_flag = _split_ssl(dsn)
    kwargs: dict = {"min_size": min_size, "max_size": max_size, "command_timeout": 60}
    if ssl_flag is not None:
        kwargs["ssl"] = ssl_flag
    deadline = asyncio.get_running_loop().time() + wait_seconds
    attempt = 0
    while True:
        attempt += 1
        try:
            pool = await asyncpg.create_pool(clean, **kwargs)
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            log.info("БД (%s) доступна", label)
            return pool
        except (OSError, asyncpg.PostgresError, asyncio.TimeoutError) as exc:
            if asyncio.get_running_loop().time() >= deadline:
                raise RuntimeError(f"Не удалось подключиться к БД ({label}) за {wait_seconds} с: {exc}") from exc
            log.warning("БД (%s) пока недоступна (попытка %s): %s", label, attempt, exc)
            await asyncio.sleep(min(2 + attempt, 10))


async def connect(cfg: Settings) -> Database:
    if not cfg.catalog_dsn:
        raise RuntimeError(
            "Не задано подключение к PostgreSQL. Укажите DATABASE_URL или DB_HOST, DB_NAME, DB_USER и DB_PASSWORD."
        )
    minimum, maximum = _pool_bounds(cfg)
    catalog = await _connect_with_retry(cfg.catalog_dsn, cfg.db_wait_seconds, "каталог Альфа-Курса", minimum, maximum)
    if cfg.bot_dsn and cfg.bot_dsn != cfg.catalog_dsn:
        store = await _connect_with_retry(cfg.bot_dsn, cfg.db_wait_seconds, "данные бота", minimum, maximum)
    else:
        store = catalog
    db = Database(catalog, store)
    await store.execute((SQL_DIR / "schema.sql").read_text(encoding="utf-8"))
    return db
