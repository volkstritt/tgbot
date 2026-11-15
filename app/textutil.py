"""Работа с текстом: чистка HTML, нарезка на фрагменты, маскирование персональных данных."""
from __future__ import annotations

import html
import json
import re
from typing import Any, Iterable

_BLOCK_END = re.compile(r"</(p|div|li|ul|ol|tr|table|blockquote|h[1-6])\s*>|<br\s*/?>", re.I)
_HEADING = re.compile(r"<h[1-6][^>]*>", re.I)
_LI = re.compile(r"<li[^>]*>", re.I)
_TAG = re.compile(r"<[^>]+>")
_INVISIBLE = re.compile("[​‌‍⁠﻿­]")
_SPACES = re.compile(r"[ \t  ]+")
_NEWLINES = re.compile(r"\n\s*\n+")

# Латинские «двойники» кириллицы: в выгрузке встречаются слова вида «Маркeтплейсы» (латинская e).
_LAT2CYR = str.maketrans("aceopxyAKMHOPCTXBE", "асеорхуАКМНОРСТХВЕ")
_MIXED_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_CYR = re.compile(r"[А-Яа-яЁё]")
_LAT = re.compile(r"[A-Za-z]")


def fix_homoglyphs(text: str) -> str:
    """Заменяет латинские буквы-двойники внутри русских слов, иначе поиск по ним не работает."""

    def repl(match: re.Match[str]) -> str:
        word = match.group(0)
        if _CYR.search(word) and _LAT.search(word):
            fixed = word.translate(_LAT2CYR)
            if not _LAT.search(fixed):
                return fixed
        return word

    return _MIXED_WORD.sub(repl, text)


def strip_html(raw: str | None, keep_headings: bool = False) -> str:
    """HTML → обычный текст. При keep_headings заголовки помечаются строкой «## Заголовок»."""
    if not raw:
        return ""
    text = _HEADING.sub("\n## " if keep_headings else "\n", raw)
    text = _LI.sub("\n• ", text)
    text = _BLOCK_END.sub("\n", text)
    text = _TAG.sub("", text)
    text = html.unescape(text)
    text = _INVISIBLE.sub("", text)
    text = _SPACES.sub(" ", text)
    lines = [line.strip() for line in text.split("\n")]
    text = _NEWLINES.sub("\n", "\n".join(line for line in lines if line))
    return fix_homoglyphs(text.strip())


def clean(raw: str | None) -> str:
    """Однострочный очищенный текст (для названий и коротких описаний)."""
    return re.sub(r"\s+", " ", strip_html(raw)).strip()


def _json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def embed_block_to_text(block_type: int, html_content: str | None, params: Any) -> str:
    """Текст одного блока *EmbedItems. Картинки, видео, баннеры и опросы в базу знаний не попадают."""
    if block_type == 0:
        return strip_html(html_content, keep_headings=True)
    data = _json(params)
    if block_type == 2:  # врезка
        return "\n".join(x for x in (clean(data.get("title")), strip_html(data.get("description"))) if x)
    if block_type == 3:  # цитата
        return strip_html(data.get("text"))
    if block_type == 4:  # список
        items = [clean(i) for i in data.get("items") or [] if isinstance(i, str)]
        title = clean(data.get("title"))
        return "\n".join(([title] if title else []) + [f"• {i}" for i in items if i])
    if block_type == 13:  # блок «что это значит»
        return "\n".join(x for x in (clean(data.get("title")), strip_html(data.get("text"))) if x)
    return ""


def split_chunks(text: str, max_len: int = 1100, min_len: int = 200) -> list[tuple[str | None, str]]:
    """Режет текст на фрагменты (раздел, содержимое) по заголовкам и абзацам."""
    chunks: list[tuple[str | None, str]] = []
    section: str | None = None
    buf: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal buf, size
        body = "\n".join(buf).strip()
        if body:
            if chunks and len(body) < min_len and chunks[-1][0] == section and len(chunks[-1][1]) + len(body) < max_len * 1.3:
                chunks[-1] = (section, chunks[-1][1] + "\n" + body)
            else:
                chunks.append((section, body))
        buf, size = [], 0

    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith("##"):
            flush()
            section = line[2:].strip()[:200] or section
            continue
        while len(line) > max_len:  # очень длинный абзац режем по предложениям
            cut = line.rfind(". ", 0, max_len)
            cut = cut + 1 if cut > max_len // 2 else max_len
            if size:
                flush()
            buf, size = [line[:cut]], cut
            flush()
            line = line[cut:].strip()
        if size + len(line) > max_len and size:
            flush()
        buf.append(line)
        size += len(line) + 1
    flush()
    return chunks


def truncate(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (". ", "! ", "? ", "\n"):
        pos = cut.rfind(sep)
        if pos > limit * 0.5:
            return cut[: pos + 1].strip()
    pos = cut.rfind(" ")
    return (cut[:pos] if pos > limit * 0.5 else cut).rstrip(",;:— ") + "…"


def esc(text: Any) -> str:
    """Экранирование для parse_mode=HTML."""
    return html.escape(str(text if text is not None else ""), quote=False)


_PHONE = re.compile(r"(?<!\d)(?:\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_NUM = re.compile(r"(?<!\d)\d{10,20}(?!\d)")  # ИНН, ОГРН, номера счетов и карт
_TG = re.compile(r"(?<!\w)@[A-Za-z_]\w{3,}")


def mask_pii(text: str) -> str:
    """Убирает из текста контакты и идентификаторы перед отправкой во внешний API."""
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[телефон]", text)
    text = _LONG_NUM.sub("[номер]", text)
    return _TG.sub("[контакт]", text)


def llm_to_html(text: str) -> str:
    """Ответ модели → безопасный HTML для Telegram (**жирный** → <b>, заголовки и списки)."""
    text = esc(text.strip())
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.S)
    text = re.sub(r"(?m)^#{1,6}\s*(.+)$", r"<b>\1</b>", text)
    text = re.sub(r"(?m)^[\*\-]\s+", "• ", text)
    return re.sub(r"\n{3,}", "\n\n", text)


def join_nonempty(parts: Iterable[str | None], sep: str = "\n") -> str:
    return sep.join(p for p in parts if p)


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 урок, 2 урока, 5 уроков."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"
