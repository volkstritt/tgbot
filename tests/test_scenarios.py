"""Сквозные сценарии из ТЗ на настоящей базе, но без Telegram и без LLM (поддельная сессия aiogram).

Нужна доступная база с восстановленным бэкапом (DATABASE_URL / DB_* из .env). Если базы нет — тесты пропускаются.
"""
import asyncio

import pytest

from app import db as dbm
from app import scheduler
from app.__main__ import prepare_index
from app.config import settings
from app.llm import LLM

from harness import Sim

TG_ID = 999000999


class NoLLM(LLM):
    enabled = False

    def __init__(self) -> None: ...

    async def complete(self, *args, **kwargs):
        return None

    async def close(self) -> None: ...


def run(scenario):
    async def wrapper():
        try:
            db = await asyncio.wait_for(dbm.connect(settings.__class__(db_wait_seconds=1)), timeout=20)
            await prepare_index(db)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"База недоступна: {exc}")
        await db.store.execute("DELETE FROM bot.users WHERE telegram_id = $1", TG_ID)
        try:
            await scenario(Sim(db, NoLLM(), tg_id=TG_ID), db)
        finally:
            await db.store.execute("DELETE FROM bot.users WHERE telegram_id = $1", TG_ID)
            await db.close()

    asyncio.run(wrapper())


def test_start_is_idempotent():
    async def scenario(s, db):
        await s.say("/start")
        assert "Альфа-Ассистент" in s.last
        await s.say("/start")
        assert await db.store.fetchval("SELECT count(*) FROM bot.users WHERE telegram_id = $1", TG_ID) == 1
    run(scenario)


def test_onboarding_saves_and_resumes():
    async def scenario(s, db):
        await s.say("/business")
        await s.click("Услуги")
        await s.click("Пропустить")
        await s.say("/menu")                       # прервали знакомство
        await s.say("/business")                   # продолжаем с третьего вопроса
        assert "Вопрос 3 из 5" in s.last
        await s.click("2–5 человек")
        await s.click("Разобраться с финансами")
        await s.click("Готово")
        await s.click("Маркетплейсы")
        await s.click("Готово")
        profile = await db.store.fetchrow(
            "SELECT p.* FROM bot.user_profiles p JOIN bot.users u ON u.id = p.user_id WHERE u.telegram_id = $1", TG_ID)
        assert profile["business_area"] == "Услуги" and profile["business_stage"] is None
        assert profile["business_tasks"] == ["Разобраться с финансами и налогами"] and profile["onboarding_step"] == 5
        await s.say("/business")                   # повторно вопросы не задаём
        assert "уже рассказывал" in s.last
    run(scenario)


def test_question_from_knowledge_base_and_unknown():
    async def scenario(s, db):
        await s.say("/questions")
        await s.say("Как открыть ИП онлайн?")
        assert "kurs.alfabank.ru" in s.texts(3) and "Удалось разобраться?" in s.last
        await s.say("как вырастить крокодила на ферме")
        assert "не нашёл достаточно информации" in s.last
        await s.say("Как мне всё это улучшить?")
        assert "Что именно ты хочешь улучшить?" in s.last
    run(scenario)


def test_material_search_and_not_found():
    async def scenario(s, db):
        await s.say("/materials")
        await s.say("договор аренды")
        await s.click("Любой формат")
        assert "Вот что нашлось" in s.texts(8)
        await s.say("/materials")
        await s.say("выращивание крокодилов")
        await s.click("Любой формат")
        assert "не нашёл подходящих материалов" in s.last
    run(scenario)


def test_course_recommendation():
    async def scenario(s, db):
        await s.say("/searchcourses")
        for answer in ("Увеличить продажи", "Начинаю с нуля", "Хочу улучшить", "Не имеет значения"):
            await s.click(answer)
        text = s.texts(8)
        assert "Почему подходит" in text and "Стоимость" in text
    run(scenario)


def test_reminder_lifecycle():
    async def scenario(s, db):
        await s.say("/notifications")
        await s.click("Создать напоминание")
        await s.say("Москва")                       # часовой пояс спрашиваем один раз
        await s.click("Выполнить бизнес-задачу")
        await s.say("Подготовить отчёт")
        await s.click("Каждый день")
        await s.click("09:00")
        assert "Подтвердить создание?" in s.last
        await s.click("Подтвердить")
        await s.click("Подтвердить")                # повторное нажатие не создаёт дубль
        user_id = await db.store.fetchval("SELECT id FROM bot.users WHERE telegram_id = $1", TG_ID)
        assert await db.store.fetchval("SELECT count(*) FROM bot.notifications WHERE user_id = $1", user_id) == 1

        await db.store.execute("UPDATE bot.notifications SET next_notification_datetime = now() - interval '1 minute' WHERE user_id = $1", user_id)
        assert await scheduler.process_due(s.bot, db, settings) == 1
        assert "Напоминание!" in s.last
        assert await scheduler.process_due(s.bot, db, settings) == 0     # второй раз не отправляется
        row = await db.store.fetchrow("SELECT * FROM bot.notifications WHERE user_id = $1", user_id)
        assert row["status"] == "active" and row["next_notification_datetime"] > row["last_sent_at"]

        await s.say("/notifications")
        await s.click("Отключить напоминания")
        await s.click("Отключить все")
        await s.click("Да, отключить")
        await db.store.execute("UPDATE bot.notifications SET next_notification_datetime = now() - interval '1 minute' WHERE user_id = $1", user_id)
        assert await scheduler.process_due(s.bot, db, settings) == 0     # при полном отключении ничего не шлём
    run(scenario)
