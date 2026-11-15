"""Определение часового пояса по городу без внешних сервисов (словарь городов + ручной выбор смещения)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_RU = {
    "Europe/Kaliningrad": "калининград",
    "Europe/Moscow": "москва мск санкт-петербург петербург спб питер казань нижний новгород ростов-на-дону ростов "
                     "краснодар сочи воронеж ярославль рязань тула тверь калуга смоленск брянск курск белгород липецк "
                     "тамбов орёл орел владимир иваново кострома вологда архангельск мурманск петрозаводск псков "
                     "великий новгород новгород сыктывкар чебоксары йошкар-ола саранск пенза киров ставрополь "
                     "махачкала грозный владикавказ нальчик севастополь симферополь майкоп элиста череповец "
                     "набережные челны подольск химки балашиха мытищи зеленоград новороссийск таганрог минск",
    "Europe/Samara": "самара тольятти ижевск",
    "Europe/Saratov": "саратов",
    "Europe/Volgograd": "волгоград",
    "Europe/Astrakhan": "астрахань",
    "Europe/Ulyanovsk": "ульяновск",
    "Asia/Yekaterinburg": "екатеринбург екб челябинск уфа пермь тюмень оренбург курган сургут нижневартовск "
                          "магнитогорск ханты-мансийск салехард нижний тагил стерлитамак",
    "Asia/Omsk": "омск",
    "Asia/Novosibirsk": "новосибирск нск",
    "Asia/Barnaul": "барнаул",
    "Asia/Tomsk": "томск",
    "Asia/Novokuznetsk": "новокузнецк кемерово",
    "Asia/Krasnoyarsk": "красноярск абакан норильск кызыл",
    "Asia/Irkutsk": "иркутск улан-удэ братск ангарск",
    "Asia/Chita": "чита",
    "Asia/Yakutsk": "якутск благовещенск",
    "Asia/Vladivostok": "владивосток хабаровск уссурийск находка комсомольск-на-амуре",
    "Asia/Sakhalin": "южно-сахалинск сахалин",
    "Asia/Magadan": "магадан",
    "Asia/Kamchatka": "петропавловск-камчатский камчатка анадырь",
    # ближнее и дальнее зарубежье
    "Asia/Almaty": "алматы алма-ата астана нур-султан караганда шымкент",
    "Asia/Tashkent": "ташкент самарканд",
    "Asia/Bishkek": "бишкек",
    "Asia/Yerevan": "ереван",
    "Asia/Tbilisi": "тбилиси батуми",
    "Asia/Baku": "баку",
    "Asia/Dubai": "дубай абу-даби",
    "Europe/Istanbul": "стамбул анкара анталья",
    "Europe/Amsterdam": "амстердам",
    "Europe/Berlin": "берлин мюнхен",
    "Europe/Paris": "париж",
    "Europe/London": "лондон",
    "Europe/Madrid": "мадрид барселона",
    "Europe/Rome": "рим милан",
    "Europe/Belgrade": "белград",
    "Europe/Prague": "прага",
    "Europe/Warsaw": "варшава",
    "Europe/Lisbon": "лиссабон",
    "Asia/Nicosia": "лимасол никосия",
    "Asia/Bangkok": "бангкок пхукет",
    "Asia/Shanghai": "пекин шанхай гуанчжоу шэньчжэнь",
    "Asia/Tokyo": "токио",
    "Asia/Seoul": "сеул",
    "Asia/Kolkata": "дели мумбаи",
    "America/New_York": "нью-йорк майами",
    "America/Los_Angeles": "лос-анджелес сан-франциско",
}

_MULTIWORD = ("нижний новгород", "великий новгород", "набережные челны", "нижний тагил", "санкт-петербург")
_CITY_TZ: dict[str, str] = {}
for _zone, _names in _RU.items():
    _text = _names
    for _mw in _MULTIWORD:
        if _mw in _text:
            _CITY_TZ[_mw] = _zone
            _text = _text.replace(_mw, " ")
    for _name in _text.split():
        _CITY_TZ.setdefault(_name, _zone)

_OFFSET = re.compile(r"^(utc|gmt|мск|msk)?\s*([+\-−])\s*(\d{1,2})(?::?(\d{2}))?$", re.I)


def normalize_city(text: str) -> str:
    text = re.sub(r"^(г\.|город|из|в|во|я из|живу в)\s+", "", text.strip().lower().replace("ё", "е"))
    return re.sub(r"\s+", " ", text).strip(" .,!")


def resolve_timezone(text: str) -> str | None:
    """«Амстердам» → Europe/Amsterdam, «UTC+5» → +05:00, «МСК+2» → +05:00. None, если не распознано."""
    raw = text.strip()
    match = _OFFSET.match(raw.replace(" ", ""))
    if match:
        base, sign, hours, minutes = match.groups()
        total = int(hours) * 60 + int(minutes or 0)
        total = -total if sign in "-−" else total
        if base and base.lower() in ("мск", "msk"):
            total += 180
        if -12 * 60 <= total <= 14 * 60:
            return format_offset(total)
        return None
    if raw.lower() in ("мск", "msk", "utc+3"):
        return "Europe/Moscow"
    try:  # пользователь мог ввести имя зоны IANA
        if "/" in raw:
            ZoneInfo(raw)
            return raw
    except (ZoneInfoNotFoundError, ValueError):
        pass
    city = normalize_city(raw)
    for variant in (city, city.replace("е", "ё")):
        if variant in _CITY_TZ:
            return _CITY_TZ[variant]
    for name, zone in _CITY_TZ.items():  # «в Казани», «казань, рт»
        if len(name) > 4 and (city.startswith(name[:-1]) or name in city):
            return zone
    return None


def format_offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    minutes = abs(minutes)
    return f"{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def get_tz(name: str | None, default: str = "Europe/Moscow") -> tzinfo:
    """Объект часового пояса по сохранённому в профиле значению (имя IANA или смещение ±HH:MM)."""
    for candidate in (name, default):
        if not candidate:
            continue
        if re.fullmatch(r"[+\-]\d{2}:\d{2}", candidate):
            sign = 1 if candidate[0] == "+" else -1
            return timezone(sign * timedelta(hours=int(candidate[1:3]), minutes=int(candidate[4:6])))
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return timezone(timedelta(hours=3))


def describe_tz(name: str | None) -> str:
    if not name:
        return "не указан"
    offset = datetime.now(get_tz(name)).utcoffset() or timedelta()
    return f"UTC{format_offset(int(offset.total_seconds() // 60))}"
