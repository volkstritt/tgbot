"""Персональный подбор курсов: профиль из БД + ответы текущего диалога → 3–5 курсов с объяснением."""
from __future__ import annotations

import re
from typing import Any

import asyncpg

from . import search
from .constants import GOALS_NEED_TOPIC, KEYWORDS, LEVEL_TO_CODE, OTHER, PRICE_TO_ACCESS, STAGE_BEGINNER
from .llm import LLM
from .qa import profile_summary
from .render import access_text
from .textutil import mask_pii, truncate


def profile_keywords(profile: dict[str, Any]) -> str:
    """Поисковые слова из профиля (сфера, стадия, задачи, интересы) — для персонального буста."""
    values = [profile.get("business_area"), profile.get("business_stage"),
              *(profile.get("business_tasks") or []), *(profile.get("learning_interests") or [])]
    return " ".join(KEYWORDS.get(v, v) for v in values if v and v not in (OTHER, "Другая задача"))


def needs_topic(answers: dict[str, str], profile: dict[str, Any]) -> bool:
    """Цель без темы («получить новые знания») и пустой профиль — нужно спросить тему."""
    if answers.get("topic"):
        return False
    return answers.get("goal") in GOALS_NEED_TOPIC and not (profile.get("business_tasks") or profile.get("learning_interests"))


def _reason(m: dict[str, Any], answers: dict[str, str], profile: dict[str, Any], level: str | None) -> str:
    parts = []
    goal = answers.get("topic") or answers.get("goal")
    topics = ", ".join((m.get("topics") or [])[:2])
    goal_words = (KEYWORDS.get(answers.get("goal") or "", "") + " " + (answers.get("topic") or "")).lower()
    related = any(w[:5] in goal_words for t in (m.get("topics") or []) + (m.get("tags") or []) for w in t.lower().split() if len(w) > 3)
    if topics and goal and goal != OTHER and related:
        parts.append(f"тема «{topics}» связана с твоей целью «{truncate(goal, 60).lower()}»")
    elif topics:
        parts.append(f"тема курса — «{topics}»")
    if m.get("level") and level:
        if m["level"] == level:
            parts.append("уровень совпадает с твоим: " + ("опыт не нужен" if level == "beginner" else "рассчитан на тех, у кого есть практика"))
        elif m["level"] == "advanced":
            parts.append("курс для тех, у кого уже есть опыт, — может быть сложновато")
        else:
            parts.append("курс базовый — подойдёт, чтобы освежить основы")
    area = profile.get("business_area")
    if area and any(i.lower() in KEYWORDS.get(area, area).lower() for i in m.get("industries") or []):
        parts.append(f"подходит для сферы «{area.lower()}»")
    if m["access"] == "free" and not m.get("is_closed"):
        parts.append("бесплатный — можно начать сразу")
    text = "; ".join(parts[:3])
    return ("Почему подходит: " + text) if text else ""


async def _llm_pick(llm: LLM, candidates: list[dict[str, Any]], answers: dict[str, str], profile: dict[str, Any]) -> list[tuple[int, str]]:
    """LLM выбирает и объясняет курсы только из списка кандидатов, найденных в каталоге."""
    listing = "\n".join(
        f"{i}. {m['title']} | темы: {', '.join(m.get('topics') or []) or '—'} | уровень: "
        f"{ {'beginner': 'без опыта', 'advanced': 'с опытом'}.get(m.get('level') or '', '—') } | {access_text(m)} | "
        f"{truncate(m.get('description'), 160)}"
        for i, m in enumerate(candidates, 1)
    )
    user = (
        f"Запрос пользователя: цель — {answers.get('goal', '—')}; тема — {mask_pii(answers.get('topic') or '—')}; "
        f"уровень — {answers.get('level', '—')}; ситуация — {answers.get('context', '—')}; "
        f"предпочтение по стоимости — {answers.get('price', '—')}.\n"
        f"Профиль бизнеса: {profile_summary(profile) or 'не заполнен'}.\n\nКурсы каталога:\n{listing}"
    )
    system = (
        "Ты помогаешь предпринимателю выбрать курс на платформе «Альфа-Курс». Выбери из списка от 3 до 5 курсов, "
        "которые лучше всего подходят под запрос, и расположи их от самого подходящего. Используй только курсы из "
        "списка и только факты из их описаний. Не навязывай платные курсы, если бесплатный подходит не хуже. "
        "Если подходящих меньше трёх — верни столько, сколько есть.\n"
        "Формат ответа — строго по одной строке на курс, без вступления:\n"
        "НОМЕР | одно предложение на «ты», почему этот курс подходит именно этому пользователю"
    )
    raw = await llm.complete(system, user, max_tokens=500)
    picks: list[tuple[int, str]] = []
    for line in (raw or "").splitlines():
        if m := re.match(r"^\s*\**(\d{1,2})\**\s*[|:.)\-–—]+\s*(.+)$", line.strip()):
            number, why = int(m.group(1)), m.group(2).strip(" *|")
            if 1 <= number <= len(candidates) and number not in [p[0] for p in picks] and why:
                picks.append((number, why[:300]))
    return picks[:5]


async def recommend_courses(
    pool: asyncpg.Pool, llm: LLM, profile: dict[str, Any], answers: dict[str, str], exclude: list[Any] | None = None
) -> tuple[list[tuple[dict[str, Any], str]], str]:
    """Возвращает ([(курс, объяснение)], пометка). Пустой список — подходящих курсов нет."""
    exclude = exclude or []
    access = PRICE_TO_ACCESS.get(answers.get("price", ""))
    level = LEVEL_TO_CODE.get(answers.get("level", ""))
    if not level and profile.get("business_stage") in STAGE_BEGINNER:
        level = "beginner"
    goal, topic = answers.get("goal"), answers.get("topic")
    boost = profile_keywords(profile)
    query = " ".join(x for x in (topic, KEYWORDS.get(goal or "", "")) if x).strip() or boost
    note = ""

    candidates: list[dict[str, Any]] = []
    if query:
        candidates = await search.search_materials(pool, query, kinds=["course"], access=access, limit=8,
                                                   exclude=exclude, boost_text=boost, level=level)
        if not candidates and access:
            candidates = await search.search_materials(pool, query, kinds=["course"], limit=8, exclude=exclude,
                                                       boost_text=boost, level=level)
            if candidates:
                note = "С таким условием по стоимости курсов по теме нет — показываю подходящие с другими условиями доступа."
        # Пользователь назвал свою тему, а в каталоге про неё почти ничего — честно говорим, что курсов нет.
        if topic and candidates and max(c["coverage"] for c in candidates) < 0.3:
            candidates = []
        if exclude:  # «подобрать другие»: слабые совпадения уже не показываем
            candidates = [c for c in candidates if c["coverage"] >= 0.3]
    elif not exclude:
        candidates = await search.list_materials(pool, ["course"], access=access, limit=8)
        note = "Ты пока мало рассказал о себе, поэтому начну с самых популярных курсов платформы."
    if not candidates:
        return [], note

    picks = await _llm_pick(llm, candidates, answers, profile) if len(candidates) > 1 else []
    if len(picks) >= min(3, len(candidates)):
        return [(candidates[n - 1], "Почему подходит: " + why) for n, why in picks], note
    return [(m, _reason(m, answers, profile, level)) for m in candidates[:5]], note
