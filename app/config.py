"""Конфигурация: всё читается из переменных окружения (или из .env рядом с проектом)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import quote

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "y", "on", "да"}


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name) or default)
    except ValueError:
        return default


def _dsn(prefix: str = "") -> str:
    """DSN из <PREFIX>DATABASE_URL либо из отдельных DB_HOST/DB_PORT/... (как удобно в compose)."""
    url = _env(f"{prefix}DATABASE_URL")
    if url:
        # asyncpg не понимает sqlalchemy-префиксы вида postgresql+asyncpg://
        return url.replace("postgresql+asyncpg://", "postgresql://").replace("postgres+asyncpg://", "postgresql://")
    host = _env(f"{prefix}DB_HOST") or _env(f"{prefix}POSTGRES_HOST")
    if not host:
        return ""
    port = _env(f"{prefix}DB_PORT") or _env(f"{prefix}POSTGRES_PORT") or "5432"
    name = _env(f"{prefix}DB_NAME") or _env(f"{prefix}POSTGRES_DB") or "courses_for_bu"
    user = _env(f"{prefix}DB_USER") or _env(f"{prefix}POSTGRES_USER") or "postgres"
    password = _env(f"{prefix}DB_PASSWORD") or _env(f"{prefix}POSTGRES_PASSWORD")
    auth = quote(user, safe="") + (":" + quote(password, safe="") if password else "")
    return f"postgresql://{auth}@{host}:{port}/{quote(name, safe='')}"


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(default_factory=lambda: _env("BOT_TOKEN") or _env("TELEGRAM_BOT_TOKEN"))
    # Прокси для доступа к api.telegram.org, если он закрыт в сети: socks5://host:port или http://host:port
    telegram_proxy: str = field(default_factory=lambda: _env("TELEGRAM_PROXY"))

    # База «Альфа-Курса» (читаем каталог и контент) и база бота (пишем профили, напоминания, индекс).
    # Если BOT_DATABASE_URL не задан — служебные таблицы бота живут в той же базе, в схеме bot.
    catalog_dsn: str = field(default_factory=_dsn)
    bot_dsn: str = field(default_factory=lambda: _dsn("BOT_"))
    db_pool_min: int = field(default_factory=lambda: _int("DB_POOL_MIN", 1))
    db_pool_max: int = field(default_factory=lambda: _int("DB_POOL_MAX", 8))
    db_wait_seconds: int = field(default_factory=lambda: _int("DB_WAIT_SECONDS", 120))
    index_refresh_hours: float = field(default_factory=lambda: _float("INDEX_REFRESH_HOURS", 6))

    # LLM: любой OpenAI-совместимый API (OpenRouter, Groq, Mistral, локальный Ollama и т. д.)
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY") or _env("OPENROUTER_API_KEY"))
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"))
    llm_models: tuple[str, ...] = field(
        default_factory=lambda: tuple(m.strip() for m in _env("LLM_MODEL", "openrouter/free").split(",") if m.strip())
    )
    llm_timeout: int = field(default_factory=lambda: _int("LLM_TIMEOUT", 60))
    llm_enabled_flag: bool = field(default_factory=lambda: _bool("LLM_ENABLED", True))

    site_base_url: str = field(default_factory=lambda: _env("SITE_BASE_URL", "https://kurs.alfabank.ru").rstrip("/"))
    utm_enabled: bool = field(default_factory=lambda: _bool("UTM_ENABLED", True))
    default_timezone: str = field(default_factory=lambda: _env("DEFAULT_TIMEZONE", "Europe/Moscow"))
    scheduler_interval: int = field(default_factory=lambda: _int("SCHEDULER_INTERVAL", 30))
    webhook_secret: str = field(default_factory=lambda: _env("WEBHOOK_SECRET"))
    cron_secret: str = field(default_factory=lambda: _env("CRON_SECRET"))
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "INFO").upper())

    @property
    def storage_dsn(self) -> str:
        return self.bot_dsn or self.catalog_dsn

    @property
    def llm_enabled(self) -> bool:
        # Локальным серверам (Ollama) ключ не нужен, поэтому достаточно нестандартного base_url.
        has_access = bool(self.llm_api_key) or "openrouter.ai" not in self.llm_base_url
        return self.llm_enabled_flag and has_access and bool(self.llm_models)


settings = Settings()
