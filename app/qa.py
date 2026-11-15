"""Ответы на вопросы по базе знаний «Альфа-Курса» (RAG).

Порядок: маскируем персональные данные → ищем фрагменты в базе знаний → оцениваем, хватает ли их →
передаём в LLM только найденные фрагменты и обезличенный профиль бизнеса → разбираем ответ.
Если фрагментов мало, LLM не вызывается: бот честно говорит, что ответа в базе нет.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from . import search
from .llm import LLM
from .textutil import esc, llm_to_html, mask_pii, truncate

log = logging.getLogger(__name__)

COVERAGE_ANSWER = 0.7    # фрагменты покрывают вопрос — можно отвечать
COVERAGE_PARTIAL = 0.45  # покрывают частично; ниже — «в базе знаний ответа нет»

# Слова, по которым одной темы не определить («как мне всё это улучшить?»).
_GENERIC = frozenset(
    "улучш все бизнес сдела дела помоч развит развива начина нача работа проблем решен реш вопрос совет "
    "поднят увелич повыс измен исправ лучш дальш тепер мен".split()
)

SYSTEM_PROMPT = """Ты — «Альфа-Ассистент», помощник предпринимателей на образовательной платформе «Альфа-Курс».

ГЛАВНОЕ ПРАВИЛО: отвечай только на основе фрагментов из блока «БАЗА ЗНАНИЙ». Не используй собственные знания
о законах, ставках, суммах, сроках и правилах — если этого нет во фрагментах, значит, ты этого не знаешь.
Не придумывай ссылки, названия материалов, цифры и примеры.

Первая строка ответа — строго одна из меток:
STATUS: ANSWER — фрагментов достаточно для ответа на вопрос;
STATUS: PARTIAL — фрагменты по теме есть, но на вопрос они отвечают лишь частично;
STATUS: CLARIFY — вопрос слишком общий или неоднозначный, нужно одно уточнение;
STATUS: NO_ANSWER — во фрагментах нет ответа на вопрос.
Вторая строка (для ANSWER и PARTIAL): SOURCES: номера использованных фрагментов через запятую.

Дальше — текст для пользователя:
• ANSWER / PARTIAL: сначала короткое объяснение сути простыми словами, затем основные составляющие,
  затем шаги по порядку (если они есть во фрагментах) и пример (только если он есть во фрагментах).
  Для PARTIAL в конце одной фразой скажи, чего в базе знаний не хватает.
• CLARIFY: один короткий уточняющий вопрос.
• NO_ANSWER: ничего не пиши.

Стиль: по-русски, на «ты», дружелюбно и по делу, до 1500 знаков. Без таблиц и ссылок; списки — через «•»,
выделение — **так**. Если известен профиль бизнеса, учитывай его (сфера, стадия, задачи), но не пересказывай."""

FOLLOWUP = {
    "detail": "Объясни тот же вопрос подробнее, по шагам, строго по фрагментам базы знаний.",
    "example": "Приведи пример по этому вопросу. Используй только примеры из фрагментов базы знаний; "
               "если примеров во фрагментах нет — ответь STATUS: NO_ANSWER.",
}


@dataclass
class Answer:
    status: str                     # answer | partial | clarify | no_answer
    text: str = ""                  # готовый HTML
    sources: list[dict[str, Any]] = field(default_factory=list)
    suggestion: dict[str, Any] | None = None
    search_text: str = ""           # по какому тексту шёл поиск (для уточняющих вопросов)
    used_llm: bool = False
    plain: str = ""                 # ответ без разметки — для истории диалога


def profile_summary(profile: dict[str, Any]) -> str:
    """Обезличенное описание бизнеса для LLM: без Telegram ID, города и любых контактов."""
    parts = []
    for label, key in (("сфера", "business_area"), ("стадия", "business_stage"), ("команда", "team_size"),
                       ("налоговый режим", "tax_regime")):
        if profile.get(key):
            parts.append(f"{label}: {profile[key]}")
    if profile.get("business_tasks"):
        parts.append("актуальные задачи: " + ", ".join(profile["business_tasks"]))
    if profile.get("learning_interests"):
        parts.append("интересы в обучении: " + ", ".join(profile["learning_interests"]))
    return "; ".join(parts)


async def is_vague(pool: asyncpg.Pool, question: str) -> bool:
    q = await search.make_query(pool, question)
    informative = [lex for lex in q.lexemes if lex not in _GENERIC]
    return len(informative) == 0


def _parse(raw: str) -> tuple[str, list[int], str]:
    status, sources, body = "answer", [], raw.strip()
    if m := re.search(r"STATUS:\s*\**\s*(ANSWER|PARTIAL|CLARIFY|NO_ANSWER)", body, re.I):
        status = m.group(1).lower()
        body = (body[: m.start()] + body[m.end():]).strip(" *\n")
    elif re.search(r"\bNO_ANSWER\b", body):
        status, body = "no_answer", ""
    if m := re.search(r"(?im)^\**\s*SOURCES:\**\s*([\d,\s\[\]]*)$", body):
        sources = [int(x) for x in re.findall(r"\d+", m.group(1))]
        body = (body[: m.start()] + body[m.end():]).strip()
    return status, sources, body


async def _sources(pool: asyncpg.Pool, chunks: list[search.Chunk], numbers: list[int], limit: int = 3) -> list[dict[str, Any]]:
    order = [chunks[n - 1] for n in numbers if 0 < n <= len(chunks)] or chunks
    ids: list[Any] = []
    for c in order:
        if c.material_id not in ids:
            ids.append(c.material_id)
    return [m for m in await search.get_materials(pool, ids[: limit + 2]) if m.get("url")][:limit]


# Вопрос о наличии или перечне курсов по теме, а не об устройстве одного курса.
_COURSE_LIST = re.compile(
    r"(?:"
    r"как(?:ие|ой|ая|ое)\s+(?:есть\s+)?курс(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b|"
    r"есть\s+ли\s+курс(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b|"
    r"(?:список|перечень)\s+курс(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b|"
    r"(?:покажи(?:те)?|найди|найти|подскажи(?:те)?)\s+(?:мне\s+)?(?:все\s+|доступные\s+)?"
    r"курс(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b|"
    r"курс(?:а|у|ом|е|ы|ов|ам|ами|ах)?\s+(?:есть|бывают)\b"
    r")",
    re.IGNORECASE,
)


def _asks_for_course_list(question: str) -> bool:
    return _COURSE_LIST.search(question.casefold().replace("ё", "е")) is not None


def _has_course_cards(chunks: list[search.Chunk]) -> bool:
    """Карточка курса из индекса: раздел «О курсе», не текст урока."""
    return any(c.kind == "course" and c.section == "О курсе" for c in chunks)


def _extractive(chunks: list[search.Chunk]) -> str:
    """Ответ без LLM: показываем найденные фрагменты как есть, с указанием источника."""
    parts = []
    for c in chunks[:3]:
        head = esc(c.title) + (f" — {esc(c.section)}" if c.section and c.section not in c.title else "")
        parts.append(f"<b>{head}</b>\n{esc(truncate(c.content, 480))}")
    return "\n\n".join(parts)


async def answer(
    pool: asyncpg.Pool,
    llm: LLM,
    question: str,
    profile: dict[str, Any] | None = None,
    history: list[tuple[str, str]] | None = None,
    mode: str | None = None,
    search_text: str | None = None,
) -> Answer:
    """mode: None — новый вопрос, detail/example — уточнение к предыдущему (поиск по search_text)."""
    question = mask_pii(question.strip())
    base_text = mask_pii(search_text) if search_text else question
    base_text = re.sub(r"\[(email|телефон|номер|контакт)\]", " ", base_text)
    chunks, coverage, query = await search.search_chunks(pool, base_text, limit=6)

    # Короткая реплика-продолжение («а для ООО?») — ищем вместе с предыдущим вопросом.
    # Незнакомые базе слова («а как с крокодилами?») так не «спасаем»: это новая тема без ответа.
    if not search_text and history and coverage < COVERAGE_ANSWER and len(query.lexemes) <= 4 and not query.unknown:
        combined = f"{history[-1][0]} {question}"
        chunks2, coverage2, _ = await search.search_chunks(pool, combined, limit=6)
        if coverage2 > coverage:
            chunks, coverage, base_text = chunks2, coverage2, combined

    result = Answer(status="no_answer", search_text=base_text)
    if not chunks or coverage < COVERAGE_PARTIAL:
        return result

    context = "\n\n".join(
        f"[{i}] {c.title}" + (f" / {c.section}" if c.section else "") + f"\n{truncate(c.content, 1100)}"
        for i, c in enumerate(chunks, 1)
    )
    business = profile_summary(profile or {})
    user_prompt = (
        f"БАЗА ЗНАНИЙ:\n{context}\n\n"
        + (f"ПРОФИЛЬ БИЗНЕСА ПОЛЬЗОВАТЕЛЯ: {business}\n\n" if business else "")
        + f"ВОПРОС: {question}"
        + (f"\n\nЗАДАНИЕ: {FOLLOWUP[mode]}" if mode in FOLLOWUP else "")
    )
    messages: list[dict[str, str]] = []
    for q, a in (history or [])[-2:]:
        messages += [{"role": "user", "content": truncate(mask_pii(q), 300)}, {"role": "assistant", "content": truncate(a, 500)}]

    raw = await llm.complete(SYSTEM_PROMPT, user_prompt, history=messages)
    if raw:
        status, numbers, body = _parse(raw)
        result.used_llm = True
        if status == "no_answer" or (not body and status != "clarify"):
            return result
        # Перечень курсов уже найден в базе: не прячем его за сообщением о неполноте.
        if status == "partial" and not mode and _asks_for_course_list(question) and _has_course_cards(chunks):
            status = "answer"
        body = truncate(body, 3000)  # режем до разметки, чтобы не разорвать HTML-тег
        result.status, result.plain, result.text = status, body, llm_to_html(body)
        if status == "clarify":
            return result
    else:
        # LLM недоступна: не сочиняем, а показываем найденные фрагменты.
        numbers = []
        result.status = "answer" if coverage >= COVERAGE_ANSWER else "partial"
        shown = chunks[3:6] if mode and len(chunks) > 3 else chunks[:3]
        result.text = "Вот что есть в материалах «Альфа-Курса» по этому вопросу:\n\n" + _extractive(shown)
        result.plain = truncate(shown[0].content, 500)
        chunks = shown

    result.sources = await _sources(pool, chunks, numbers)
    seen = [m["id"] for m in result.sources]
    courses = await search.search_materials(pool, base_text, kinds=["course"], limit=1, exclude=seen, min_coverage=0.6)
    result.suggestion = courses[0] if courses else None
    return result
