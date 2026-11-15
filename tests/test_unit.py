"""Тесты логики, которой не нужна база данных."""
import asyncio
from datetime import date, datetime, time, timezone

import aiohttp

from app import schedule, textutil, timezones
from app.config import Settings
from app.llm import LLM
from app import qa, search
from app.qa import _parse, profile_summary
from app.render import access_text, card, with_utm

TODAY = date(2026, 11, 13)  # пятница
MSK = timezones.get_tz("Europe/Moscow")


def test_parse_date():
    assert schedule.parse_date("завтра в 10", TODAY) == date(2026, 11, 14)
    assert schedule.parse_date("25.12", TODAY) == date(2026, 12, 25)
    assert schedule.parse_date("5 мая", TODAY) == date(2027, 5, 5)
    assert schedule.parse_date("в понедельник", TODAY) == date(2026, 11, 16)
    assert schedule.parse_date("через 3 дня", TODAY) == date(2026, 11, 16)
    assert schedule.parse_date("31.02", TODAY) is None
    assert schedule.parse_date("когда-нибудь", TODAY) is None


def test_parse_time():
    assert schedule.parse_time("в 9:30") == time(9, 30)
    assert schedule.parse_time("в 7 вечера") == time(19, 0)
    assert schedule.parse_time("18") == time(18, 0)
    assert schedule.parse_time("25 часов") is None


def test_extract_title_and_repeat():
    assert schedule.extract_title("Напомни мне завтра в 10 заплатить налог") == "Заплатить налог"
    assert schedule.extract_title("напоминай каждый день в 9 проверять заявки") == "Проверять заявки"
    assert schedule.guess_repeat("напоминай каждый день в 9") == "daily"
    assert schedule.guess_repeat("по будням в 8") == "weekdays"
    assert schedule.guess_repeat("завтра в 10") is None


def test_next_occurrence():
    now = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)  # пятница, 15:00 МСК
    base = schedule.to_utc(date(2026, 1, 31), time(10, 0), MSK)
    local = lambda kind, n=None: schedule.next_occurrence(kind, n, base, now, MSK).astimezone(MSK)  # noqa: E731
    assert local("daily").date() == date(2026, 11, 14)
    assert local("weekdays").date() == date(2026, 11, 16)          # выходные пропускаются
    assert local("monthly").date() == date(2026, 11, 30)           # 31-е → последний день месяца
    assert local("yearly").date() == date(2027, 1, 31)
    assert local("daily").hour == 10
    assert schedule.next_occurrence("once", None, base, now, MSK) is None


def test_first_occurrence_not_in_past():
    now = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)
    first = schedule.first_occurrence("daily", None, TODAY, time(9, 0), MSK, now)  # 09:00 уже прошло
    assert first.astimezone(MSK).date() == date(2026, 11, 14)


def test_timezones():
    assert timezones.resolve_timezone("Амстердам") == "Europe/Amsterdam"
    assert timezones.resolve_timezone("г. Нижний Новгород") == "Europe/Moscow"
    assert timezones.resolve_timezone("Екатеринбург") == "Asia/Yekaterinburg"
    assert timezones.resolve_timezone("UTC+5") == "+05:00"
    assert timezones.resolve_timezone("МСК+2") == "+05:00"
    assert timezones.resolve_timezone("Урюпинск") is None
    assert timezones.describe_tz("+05:00") == "UTC+05:00"


def test_html_and_chunks():
    html = "<h2>Что такое УСН</h2><p>Упрощённая&nbsp;система.</p><ul><li>6%</li><li>15%</li></ul>"
    text = textutil.strip_html(html, keep_headings=True)
    assert text.startswith("## Что такое УСН")
    assert "• 6%" in text
    chunks = textutil.split_chunks(text)
    assert chunks[0][0] == "Что такое УСН" and "Упрощённая система" in chunks[0][1]
    assert textutil.fix_homoglyphs("Маркeтплейсы") == "Маркетплейсы"   # латинская e внутри русского слова
    assert textutil.fix_homoglyphs("Wildberries") == "Wildberries"


def test_mask_pii():
    masked = textutil.mask_pii("Пишите на ivan@mail.ru или +7 (999) 123-45-67, ИНН 770123456789")
    assert "ivan@mail.ru" not in masked and "123-45-67" not in masked and "770123456789" not in masked


def test_profile_summary_has_no_identifiers():
    summary = profile_summary({"business_area": "Услуги", "city": "Казань", "timezone": "Europe/Moscow",
                               "business_tasks": ["Увеличить продажи"], "user_id": 42})
    assert "Услуги" in summary and "Казань" not in summary and "42" not in summary


def test_parse_llm_answer():
    assert _parse("STATUS: ANSWER\nSOURCES: 1, 3\nТекст ответа") == ("answer", [1, 3], "Текст ответа")
    assert _parse("STATUS: NO_ANSWER")[0] == "no_answer"
    assert _parse("**STATUS: PARTIAL**\nSOURCES: [2]\nЧастично")[:2] == ("partial", [2])
    assert _parse("Просто текст без метки")[0] == "answer"


def test_paid_course_card_hides_details():
    course = {"id": "x", "kind": "course", "title": "Платный курс", "description": "Описание", "access": "paid",
              "cost": 3990, "benefits": "ПОДРОБНАЯ ПРОГРАММА", "url": "https://kurs.alfabank.ru/courses/x/",
              "is_partner": False, "is_closed": False, "is_certified": True, "lessons": 7, "duration": "4 часа"}
    text = card(course)
    assert "3 990 ₽" in text and "ПОДРОБНАЯ ПРОГРАММА" not in text and "сертификат" in text
    assert access_text({**course, "access": "free", "cost": None}) == "бесплатно"
    assert "utm_source=telegram" in with_utm(course["url"], "search")


class _Response:
    def __init__(self, status: int, data: dict | None = None, body: str = "") -> None:
        self.status = status
        self._data = data or {}
        self._body = body

    async def json(self, content_type: str | None = None) -> dict:
        return self._data

    async def text(self) -> str:
        return self._body

    async def __aenter__(self) -> "_Response":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Session:
    def __init__(self, responses: list[_Response]) -> None:
        self._responses = list(responses)
        self.payloads: list[dict] = []
        self.closed = False

    def post(self, url: str, json: dict, headers: dict) -> _Response:
        self.payloads.append(json)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _llm(*models: str) -> tuple[LLM, _Session]:
    cfg = Settings(
        llm_api_key="test-key",
        llm_base_url="https://llm.example/v1",
        llm_models=models or ("model-a",),
        llm_enabled_flag=True,
        llm_timeout=5,
    )
    llm = LLM(cfg)
    session = _Session([])
    llm._session = session
    return llm, session


def _choice(content: str | None, finish: str) -> dict:
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}], "model": "served"}


def _run(responses: list[_Response], *models: str, max_tokens: int = 900) -> tuple[str | None, list[dict]]:
    llm, session = _llm(*models)
    session._responses = list(responses)
    result = asyncio.run(llm.complete("система", "вопрос", max_tokens=max_tokens))
    return result, session.payloads


def test_llm_length_moves_to_second_model():
    text, payloads = _run([
        _Response(200, _choice("**Курс по маркет", "length")),
        _Response(200, _choice("Полный ответ", "stop")),
    ], "model-a", "model-b")
    assert text == "Полный ответ"
    assert [item["model"] for item in payloads] == ["model-a", "model-b"]
    assert [item["max_tokens"] for item in payloads] == [900, 900]


def test_llm_empty_moves_to_second_model():
    text, payloads = _run([
        _Response(200, _choice(None, "stop")),
        _Response(200, _choice("Ответ второй модели", "stop")),
    ], "model-a", "model-b")
    assert text == "Ответ второй модели"
    assert [item["max_tokens"] for item in payloads] == [900, 900]


def test_llm_returns_stop_without_second_model():
    text, payloads = _run(
        [_Response(200, _choice("<think>черновик</think>Готовый ответ", "stop"))],
        "model-a", "model-b",
    )
    assert text == "Готовый ответ"
    assert [item["model"] for item in payloads] == ["model-a"]
    assert [item["max_tokens"] for item in payloads] == [900]


def test_llm_two_failures_return_none():
    text, payloads = _run([
        _Response(200, _choice("обрывок", "length")),
        _Response(200, _choice("ещё обрывок", "length")),
        _Response(200, _choice("третья модель", "stop")),
    ], "model-a", "model-b", "model-c")
    assert text is None
    assert [item["model"] for item in payloads] == ["model-a", "model-b"]
    assert [item["max_tokens"] for item in payloads] == [900, 900]


def test_llm_http_500_moves_to_second_model():
    text, payloads = _run([
        _Response(500, body="unavailable"),
        _Response(200, _choice("ответ запасной модели", "stop")),
    ], "model-a", "model-b")
    assert text == "ответ запасной модели"
    assert [item["model"] for item in payloads] == ["model-a", "model-b"]
    assert [item["max_tokens"] for item in payloads] == [900, 900]


def test_llm_timeout_moves_to_second_model(caplog):
    caplog.set_level("INFO")
    text, payloads = _run([
        TimeoutError(),
        _Response(200, _choice("после таймаута", "stop")),
    ], "model-a", "model-b")
    assert text == "после таймаута"
    assert [item["model"] for item in payloads] == ["model-a", "model-b"]
    assert "finish_reason=, completion_tokens=, reasoning_tokens=" in caplog.text
    assert "причина: timeout" in caplog.text
    assert "test-key" not in caplog.text


def _chunk(kind: str = "course", section: str = "О курсе") -> search.Chunk:
    return search.Chunk(1, "course-1", kind, "Маркетинг для бизнеса", section, "Описание курса", 1.0, 1.0, set())


class _FixedLLM:
    def __init__(self, raw: str | None) -> None:
        self.raw = raw

    async def complete(self, system: str, user: str, history: list | None = None, max_tokens: int = 900) -> str | None:
        return self.raw


def _answer(question: str, raw: str | None, chunks: list[search.Chunk], monkeypatch) -> qa.Answer:
    async def chunks_found(*args, **kwargs):
        return chunks, 0.9, search.Query(["маркет"], {"маркет": 1.0}, 1.0)

    async def no_rows(*args, **kwargs):
        return []

    monkeypatch.setattr(search, "search_chunks", chunks_found)
    monkeypatch.setattr(search, "get_materials", no_rows)
    monkeypatch.setattr(search, "search_materials", no_rows)
    return asyncio.run(qa.answer(None, _FixedLLM(raw), question))


def test_course_list_partial_becomes_answer(monkeypatch):
    ans = _answer(
        "Какие есть курсы по маркетингу?",
        "STATUS: PARTIAL\nSOURCES: 1\nНашёлся курс по маркетингу.",
        [_chunk()],
        monkeypatch,
    )
    assert ans.status == "answer"
    assert "Нашёлся курс по маркетингу." in ans.plain


def test_course_list_without_cards_stays_partial(monkeypatch):
    ans = _answer(
        "Какие есть курсы по маркетингу?",
        "STATUS: PARTIAL\nSOURCES: 1\nЕсть только статья.",
        [_chunk(kind="article", section="Статья")],
        monkeypatch,
    )
    assert ans.status == "partial"


def test_informational_partial_stays_partial(monkeypatch):
    ans = _answer(
        "Как платить налог при УСН?",
        "STATUS: PARTIAL\nSOURCES: 1\nСтавка зависит от режима.",
        [_chunk()],
        monkeypatch,
    )
    assert ans.status == "partial"


def test_course_list_answer_stays_answer(monkeypatch):
    ans = _answer(
        "Какие есть курсы по маркетингу?",
        "STATUS: ANSWER\nSOURCES: 1\nВот курс по маркетингу.",
        [_chunk()],
        monkeypatch,
    )
    assert ans.status == "answer"
    assert ans.plain == "Вот курс по маркетингу."


def test_course_list_no_answer_stays_no_answer(monkeypatch):
    ans = _answer(
        "Какие есть курсы по маркетингу?",
        "STATUS: NO_ANSWER",
        [_chunk()],
        monkeypatch,
    )
    assert ans.status == "no_answer"
    assert ans.text == ""


def test_llm_single_model_makes_one_request():
    text, payloads = _run([
        _Response(503, body="busy"),
        _Response(200, _choice("повтор не нужен", "stop")),
    ], "model-a")
    assert text is None
    assert [item["model"] for item in payloads] == ["model-a"]


def test_llm_json_error_moves_to_second_model():
    text, payloads = _run([
        _Response(200, ["не объект"]),
        _Response(200, _choice("после ошибки разбора", "stop")),
    ], "model-a", "model-b")
    assert text == "после ошибки разбора"
    assert len(payloads) == 2


def test_llm_particle_sends_low_reasoning_effort():
    text, payloads = _run([
        _Response(200, _choice("<think>черновик</think>Готовый ответ", "stop")),
        _Response(200, _choice("вторая модель", "stop")),
    ], "particle-ai/particle-1:free", "model-b", max_tokens=900)
    assert text == "Готовый ответ"
    assert [item["model"] for item in payloads] == ["particle-ai/particle-1:free"]
    assert payloads[0]["max_tokens"] == 900
    assert payloads[0]["reasoning_effort"] == "low"


def test_llm_ernie_and_other_models_omit_reasoning_effort():
    _, ernie = _run([_Response(200, _choice("ответ", "stop"))], "baidu/ernie-5.5-flash-preview:free")
    _, other = _run([_Response(200, _choice("ответ", "stop"))], "model-a")
    assert "reasoning_effort" not in ernie[0]
    assert "reasoning_effort" not in other[0]


def test_llm_particle_length_moves_to_second_model():
    text, payloads = _run([
        _Response(200, _choice("обрывок", "length")),
        _Response(200, _choice("ответ второй модели", "stop")),
    ], "particle-ai/particle-1:free", "baidu/ernie-5.5-flash-preview:free")
    assert text == "ответ второй модели"
    assert payloads[0]["reasoning_effort"] == "low"
    assert payloads[0]["max_tokens"] == 900
    assert "reasoning_effort" not in payloads[1]
    assert payloads[1]["max_tokens"] == 900


def test_llm_particle_http_400_moves_to_second_model():
    text, payloads = _run([
        _Response(400, body="bad request"),
        _Response(200, _choice("ответ запасной модели", "stop")),
        _Response(200, _choice("третья модель", "stop")),
    ], "particle-ai/particle-1:free", "model-b", "model-c")
    assert text == "ответ запасной модели"
    assert [item["model"] for item in payloads] == ["particle-ai/particle-1:free", "model-b"]
    assert payloads[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in payloads[1]


def test_llm_particle_two_failures_return_none():
    text, payloads = _run([
        _Response(400, body="bad request"),
        TimeoutError(),
    ], "particle-ai/particle-1:free", "model-b")
    assert text is None
    assert len(payloads) == 2


def test_llm_network_error_moves_to_second_model():
    text, payloads = _run([
        aiohttp.ClientConnectionError("down"),
        _Response(200, _choice("после сети", "stop")),
    ], "model-a", "model-b")
    assert text == "после сети"
    assert [item["model"] for item in payloads] == ["model-a", "model-b"]
