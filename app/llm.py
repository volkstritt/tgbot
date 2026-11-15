"""Клиент LLM: любой OpenAI-совместимый Chat Completions API (по умолчанию — бесплатные модели OpenRouter).

Если ключ не задан, лимит исчерпан или сервис недоступен, complete() возвращает None,
а бот продолжает работать на поиске по базе знаний (без генерации текста).
"""
from __future__ import annotations

import logging
import re
import time

import aiohttp

from .config import Settings

log = logging.getLogger(__name__)
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
# Один пользовательский вызов: не больше двух HTTP-запросов на все модели.
_MAX_REQUESTS = 2


def _visible_text(message: object) -> str:
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        pieces: list[str] = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                pieces.append(part["text"])
        text = "".join(pieces)
    else:
        return ""
    return _THINK.sub("", text).strip()


def _metric(value: object) -> str:
    return "" if value is None else str(value)


def _usage_metrics(data: dict) -> tuple[str, str]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    return _metric(usage.get("completion_tokens")), _metric(details.get("reasoning_tokens"))


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _log_request(
    number: int, requested: str, served: str, elapsed_ms: int, finish: str, completion: str, reasoning: str,
) -> None:
    log.info(
        "LLM запрос %s: модель %s, ответ %s, %s мс, finish_reason=%s, completion_tokens=%s, reasoning_tokens=%s",
        number, requested, served, elapsed_ms, finish, completion, reasoning,
    )


class LLM:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        self._session: aiohttp.ClientSession | None = None

    @property
    def enabled(self) -> bool:
        return self.cfg.llm_enabled

    async def _client(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.cfg.llm_timeout), trust_env=True)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def complete(self, system: str, user: str, history: list[dict[str, str]] | None = None,
                       max_tokens: int = 900, temperature: float = 0.2) -> str | None:
        if not self.enabled:
            return None
        messages = [{"role": "system", "content": system}, *(history or []), {"role": "user", "content": user}]
        headers = {"Content-Type": "application/json"}
        if self.cfg.llm_api_key:
            headers["Authorization"] = f"Bearer {self.cfg.llm_api_key}"
        session = await self._client()
        models = list(self.cfg.llm_models)[:_MAX_REQUESTS]
        for attempt, model in enumerate(models, 1):
            payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
            if model == "particle-ai/particle-1:free":
                payload["reasoning_effort"] = "low"
            started = time.perf_counter()
            served = finish = completion = reasoning = ""
            try:
                async with session.post(f"{self.cfg.llm_base_url}/chat/completions", json=payload, headers=headers) as resp:
                    if resp.status != 200:
                        body = (await resp.text())[:300]
                        log.warning("LLM %s: HTTP %s %s", model, resp.status, body)
                        reason = f"HTTP {resp.status}"
                    else:
                        data = await resp.json(content_type=None)
                        if not isinstance(data, dict):
                            reason = "ошибка JSON"
                        else:
                            choices = data.get("choices") or []
                            choice = choices[0] if choices and isinstance(choices[0], dict) else {}
                            served = _metric(data.get("model"))
                            finish = _metric(choice.get("finish_reason"))
                            completion, reasoning = _usage_metrics(data)
                            content = _visible_text(choice.get("message"))
                            if finish == "length":
                                reason = "length"
                            elif content:
                                _log_request(attempt, model, served, _elapsed_ms(started), finish, completion, reasoning)
                                return content
                            else:
                                reason = "пустой ответ"
            except TimeoutError:
                reason = "timeout"
            except aiohttp.ClientError:
                reason = "сетевая ошибка"
            except ValueError:
                reason = "ошибка JSON"
            _log_request(attempt, model, served, _elapsed_ms(started), finish, completion, reasoning)
            if attempt < len(models):
                log.warning("LLM %s: переход к следующей модели, причина: %s", model, reason)
            else:
                log.warning("LLM %s: пригодного ответа нет, причина: %s", model, reason)
        return None
